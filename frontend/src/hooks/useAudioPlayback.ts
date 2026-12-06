/**
 * 音频播放引擎外部状态同步 Hook 与毫秒/24fps 帧号格式化辅助函数。
 *
 * 核心功能与职责：
 * - 通过 `useEffect` 绑定并清理 `HTMLAudioElement` 的播放、暂停、进度与结束事件
 * - 提供 `playRange` 区间试听与 `formatMsToTimestamp` / `formatMsToFrame24` 换算工具
 *
 * 关联功能文档：
 * - features/02-timeline-and-lyric-alignment.md
 * - features/11-frontend-m3-workbench-and-shared-ui.md
 */

import { useCallback, useEffect, useRef, useState } from "react";

export interface AudioPlaybackState {
  readonly isPlaying: boolean;
  readonly currentTimeMs: number;
  readonly durationMs: number;
  readonly playSegment: (startMs: number, endMs?: number) => void;
  readonly togglePlay: () => void;
  readonly seekToMs: (targetMs: number) => void;
  readonly stop: () => void;
}

export function formatMsToTimestamp(ms: number): string {
  const safeMs = Math.max(0, Math.round(ms));
  const totalSec = Math.floor(safeMs / 1000);
  const minutes = Math.floor(totalSec / 60);
  const seconds = totalSec % 60;
  const millis = safeMs % 1000;
  return `${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}.${String(millis).padStart(3, "0")}`;
}

export function formatMsToFrame24(ms: number): string {
  const safeMs = Math.max(0, Math.round(ms));
  return `F${Math.round((safeMs * 24) / 1000)}`;
}

/** Synchronizes React playback controls with an external HTMLAudioElement. */
export function useAudioPlayback(mediaUrl: string | null): AudioPlaybackState {
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const segmentEndMsRef = useRef<number | null>(null);
  const rafIdRef = useRef<number | null>(null);
  const [isPlaying, setIsPlaying] = useState(false);
  const [currentTimeMs, setCurrentTimeMs] = useState(0);
  const [durationMs, setDurationMs] = useState(0);

  const stopMonitorLoop = useCallback((): void => {
    if (rafIdRef.current !== null) {
      window.cancelAnimationFrame(rafIdRef.current);
      rafIdRef.current = null;
    }
  }, []);

  const startMonitorLoop = useCallback((): void => {
    stopMonitorLoop();
    const tick = (): void => {
      const audio = audioRef.current;
      const endMs = segmentEndMsRef.current;
      if (!audio || endMs === null || audio.paused) {
        rafIdRef.current = null;
        return;
      }
      const ms = Math.round(audio.currentTime * 1000);
      setCurrentTimeMs(ms);
      if (ms >= endMs - 15) {
        audio.pause();
        audio.currentTime = endMs / 1000;
        setCurrentTimeMs(endMs);
        segmentEndMsRef.current = null;
        rafIdRef.current = null;
        setIsPlaying(false);
        return;
      }
      rafIdRef.current = window.requestAnimationFrame(tick);
    };
    rafIdRef.current = window.requestAnimationFrame(tick);
  }, [stopMonitorLoop]);

  useEffect(() => {
    if (!mediaUrl) {
      stopMonitorLoop();
      audioRef.current = null;
      segmentEndMsRef.current = null;
      setIsPlaying(false);
      setCurrentTimeMs(0);
      setDurationMs(0);
      return;
    }

    const audio = new Audio(mediaUrl);
    audioRef.current = audio;

    const handleTimeUpdate = (): void => {
      const ms = Math.round(audio.currentTime * 1000);
      setCurrentTimeMs(ms);
      if (segmentEndMsRef.current !== null && ms >= segmentEndMsRef.current - 15) {
        audio.pause();
        stopMonitorLoop();
        segmentEndMsRef.current = null;
        setIsPlaying(false);
      }
    };

    const handleLoadedMetadata = (): void => {
      if (Number.isFinite(audio.duration)) {
        setDurationMs(Math.round(audio.duration * 1000));
      }
    };

    const handleEnded = (): void => {
      stopMonitorLoop();
      segmentEndMsRef.current = null;
      setIsPlaying(false);
    };

    audio.addEventListener("timeupdate", handleTimeUpdate);
    audio.addEventListener("loadedmetadata", handleLoadedMetadata);
    audio.addEventListener("ended", handleEnded);

    return () => {
      stopMonitorLoop();
      audio.pause();
      audio.removeEventListener("timeupdate", handleTimeUpdate);
      audio.removeEventListener("loadedmetadata", handleLoadedMetadata);
      audio.removeEventListener("ended", handleEnded);
      audioRef.current = null;
      segmentEndMsRef.current = null;
    };
  }, [mediaUrl, stopMonitorLoop]);

  const playSegment = useCallback(
    (startMs: number, endMs?: number): void => {
      const audio = audioRef.current;
      if (!audio) {
        return;
      }
      stopMonitorLoop();
      segmentEndMsRef.current = endMs ?? null;
      audio.currentTime = Math.max(0, startMs / 1000);
      setCurrentTimeMs(Math.max(0, startMs));
      void audio.play().then(
        () => {
          setIsPlaying(true);
          if (endMs !== undefined) {
            startMonitorLoop();
          }
        },
        () => setIsPlaying(false)
      );
    },
    [startMonitorLoop, stopMonitorLoop]
  );

  const togglePlay = useCallback((): void => {
    const audio = audioRef.current;
    if (!audio) {
      return;
    }
    if (!audio.paused) {
      stopMonitorLoop();
      audio.pause();
      segmentEndMsRef.current = null;
      setIsPlaying(false);
    } else {
      void audio.play().then(
        () => setIsPlaying(true),
        () => setIsPlaying(false)
      );
    }
  }, [stopMonitorLoop]);

  const seekToMs = useCallback((targetMs: number): void => {
    const audio = audioRef.current;
    if (!audio) {
      return;
    }
    const clamped = Math.max(0, targetMs);
    audio.currentTime = clamped / 1000;
    setCurrentTimeMs(clamped);
  }, []);

  const stop = useCallback((): void => {
    const audio = audioRef.current;
    if (!audio) {
      return;
    }
    stopMonitorLoop();
    audio.pause();
    audio.currentTime = 0;
    segmentEndMsRef.current = null;
    setIsPlaying(false);
    setCurrentTimeMs(0);
  }, [stopMonitorLoop]);

  return {
    isPlaying,
    currentTimeMs,
    durationMs,
    playSegment,
    togglePlay,
    seekToMs,
    stop,
  };
}
