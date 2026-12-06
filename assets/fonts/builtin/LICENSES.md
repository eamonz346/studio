# Built-in Fonts & Licenses (`assets/fonts/builtin`)

All 5 built-in Chinese fonts listed here are released under the **SIL Open Font License 1.1 (OFL-1.1)**, permitting free commercial and non-commercial use, bundling, and embedding in music videos.

> **Build-Time Download Policy**: Font binaries (`*.ttf` / `*.otf`, ~52 MB total) are intentionally ignored by `.gitignore` and not committed to Git. Their official upstream URLs and SHA-256 checksums are pinned in [`manifest.json`](./manifest.json). Run `studio-fonts` (or `python -m studio.subtitles.font_downloader`, or `pnpm --dir frontend run fonts:sync`) during build or deployment to download and verify them locally. Set `STUDIO_FONT_MIRROR_PREFIX` if a GitHub download mirror is needed.

| `font_id` | Display Name | File | Upstream Repository | License |
|---|---|---|---|---|
| `noto_sans_sc` | 思源黑体 Bold (Noto Sans SC) | `NotoSansSC-Bold.otf` | https://github.com/notofonts/noto-cjk | SIL OFL 1.1 |
| `noto_serif_sc` | 思源宋体 SemiBold (Noto Serif SC) | `NotoSerifSC-SemiBold.otf` | https://github.com/notofonts/noto-cjk | SIL OFL 1.1 |
| `lxgw_wenkai` | 霞鹜文楷 (LXGW WenKai) | `LXGWWenKai-Medium.ttf` | https://github.com/lxgw/LxgwWenKai | SIL OFL 1.1 |
| `smiley_sans` | 得意黑 (Smiley Sans Oblique) | `SmileySans-Oblique.ttf` | https://github.com/atelier-anchor/smiley-sans | SIL OFL 1.1 |
| `ma_shan_zheng` | 马善政毛笔楷书 (Ma Shan Zheng) | `MaShanZheng-Regular.ttf` | https://github.com/google/fonts/tree/main/ofl/mashanzheng | SIL OFL 1.1 |
