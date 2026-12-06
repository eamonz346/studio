"""全仓代码文件头注释与 `features/` 功能文档双向联动自动化守护测试。

核心功能与职责：
- 校验 `features/*.md` 命名规范、索引登记与 5 节强制结构完整性
- 校验全仓 Python 与 TypeScript/TSX 文件的多行头注释、行宽与文档引用真实性
- 校验代码文件头 `关联功能文档` 与功能文档第 4 节关联清单 100% 双向对称

关联功能文档：
- features/12-platform-app-bootstrap-and-governance.md
"""

from __future__ import annotations

import ast
import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
FEATURES_DIR = REPO_ROOT / "features"
FEATURE_FILENAME_RE = re.compile(r"^\d{2}-[a-z0-9-]+\.md$")
FEATURE_REF_RE = re.compile(r"^-\s+(features/\d{2}-[a-z0-9-]+\.md)\s*$")
DOC_CODE_LINK_RE = re.compile(r"^-\s+\[`([^`]+)`\]\(\.\./([^)]+)\)[：:]\s*.+$")

REQUIRED_FEATURE_HEADINGS = (
    "## 1. 功能概述",
    "## 2. 设计背景与动机",
    "## 3. 具体实现方案",
    "## 4. 关联代码文件清单",
    "## 5. 变更记录",
)


def _iter_python_code_files() -> list[Path]:
    files: list[Path] = []
    for base_name in ("src", "tests"):
        base_dir = REPO_ROOT / base_name
        for path in sorted(base_dir.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            files.append(path)
    return files


def _iter_frontend_ts_files() -> list[Path]:
    files: list[Path] = []
    vite_cfg = REPO_ROOT / "frontend" / "vite.config.ts"
    if vite_cfg.is_file():
        files.append(vite_cfg)
    src_dir = REPO_ROOT / "frontend" / "src"
    for path in sorted(src_dir.rglob("*")):
        if path.is_file() and path.suffix in {".ts", ".tsx"}:
            files.append(path)
    return files


def _extract_feature_refs_from_header(header_text: str, *, is_jsdoc: bool) -> list[str]:
    refs: list[str] = []
    in_section = False
    for raw_line in header_text.splitlines():
        line = raw_line.strip()
        if is_jsdoc:
            if line in {"/**", "*/", "*"}:
                line = ""
            elif line.startswith("* "):
                line = line[2:].strip()
            elif line.startswith("*"):
                line = line[1:].strip()
        if line == "关联功能文档：":
            in_section = True
            continue
        if in_section:
            if not line:
                continue
            match = FEATURE_REF_RE.match(line)
            if match:
                refs.append(match.group(1))
            elif line.endswith("："):
                break
    return refs


def _extract_python_header_refs(path: Path) -> tuple[str, list[str]]:
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(path))
    if not tree.body or not isinstance(tree.body[0], ast.Expr):
        raise AssertionError(f"{path.relative_to(REPO_ROOT).as_posix()} 缺少首行模块 docstring。")
    value = tree.body[0].value
    if not isinstance(value, ast.Constant) or not isinstance(value.value, str):
        raise AssertionError(f"{path.relative_to(REPO_ROOT).as_posix()} 首条语句不是字符串 docstring。")
    doc = ast.get_docstring(tree, clean=False)
    assert doc is not None
    return doc, _extract_feature_refs_from_header(doc, is_jsdoc=False)


def _extract_jsdoc_header_refs(path: Path) -> tuple[str, list[str]]:
    source = path.read_text(encoding="utf-8")
    if not source.startswith("/**"):
        raise AssertionError(f"{path.relative_to(REPO_ROOT).as_posix()} 未以 JSDoc 注释 `/**` 开头。")
    end_idx = source.find("*/")
    if end_idx == -1:
        raise AssertionError(f"{path.relative_to(REPO_ROOT).as_posix()} 的顶部 JSDoc 注释未闭合。")
    block = source[: end_idx + 2]
    return block, _extract_feature_refs_from_header(block, is_jsdoc=True)


def _extract_section_4_code_paths(doc_path: Path) -> list[str]:
    lines = doc_path.read_text(encoding="utf-8").splitlines()
    in_sec4 = False
    code_paths: list[str] = []
    for raw_line in lines:
        stripped = raw_line.strip()
        if stripped.startswith("## 4. 关联代码文件清单"):
            in_sec4 = True
            continue
        if in_sec4 and stripped.startswith("## "):
            break
        if in_sec4 and stripped.startswith("- "):
            match = DOC_CODE_LINK_RE.match(stripped)
            if not match:
                raise AssertionError(
                    f"{doc_path.relative_to(REPO_ROOT).as_posix()} 第 4 节条目格式不规范: {stripped}"
                )
            display_path, target_path = match.group(1), match.group(2)
            if display_path != target_path:
                raise AssertionError(
                    f"{doc_path.relative_to(REPO_ROOT).as_posix()} 显示路径与链接目标不一致: "
                    f"{display_path} != {target_path}"
                )
            code_paths.append(display_path)
    return code_paths


class DocsAndHeadersGovernanceTests(unittest.TestCase):
    """Enforce AGENTS.md §7 code-header and feature-doc bidirectional governance."""

    def test_all_feature_docs_indexed_and_structured(self) -> None:
        readme_path = FEATURES_DIR / "README.md"
        self.assertTrue(readme_path.is_file(), "缺少 features/README.md 索引文件。")
        readme_text = readme_path.read_text(encoding="utf-8")

        feature_docs = sorted(
            p for p in FEATURES_DIR.glob("*.md") if p.name != "README.md"
        )
        self.assertGreaterEqual(len(feature_docs), 1, "features/ 目录下至少应有一份功能文档。")

        for doc_path in feature_docs:
            self.assertRegex(
                doc_path.name,
                FEATURE_FILENAME_RE,
                f"功能文档命名不符合 NN-slug.md 规范: {doc_path.name}",
            )
            self.assertIn(
                f"({doc_path.name})",
                readme_text,
                f"features/README.md 未登记索引链接: {doc_path.name}",
            )
            content = doc_path.read_text(encoding="utf-8")
            for heading in REQUIRED_FEATURE_HEADINGS:
                self.assertIn(
                    heading,
                    content,
                    f"{doc_path.name} 缺少必需章节标题: {heading}",
                )

    def test_all_python_files_have_multiline_header_and_feature_links(self) -> None:
        py_files = _iter_python_code_files()
        self.assertGreater(len(py_files), 0)

        for path in py_files:
            rel = path.relative_to(REPO_ROOT).as_posix()
            doc, refs = _extract_python_header_refs(path)
            lines = doc.splitlines()
            self.assertGreaterEqual(len(lines), 4, f"{rel} 顶部 docstring 必须采用多行结构化说明。")
            for line_no, line in enumerate(lines, start=1):
                self.assertLessEqual(
                    len(line),
                    100,
                    f"{rel} 顶部 docstring 第 {line_no} 行超过 100 字符: {line}",
                )
            self.assertIn("核心功能与职责：", doc, f"{rel} 缺少 `核心功能与职责：` 段落。")
            self.assertIn("关联功能文档：", doc, f"{rel} 缺少 `关联功能文档：` 段落。")
            self.assertGreaterEqual(len(refs), 1, f"{rel} 至少需关联 1 份 features/NN-*.md 文档。")
            for ref in refs:
                self.assertTrue(
                    (REPO_ROOT / ref).is_file(),
                    f"{rel} 引用了不存在的功能文档: {ref}",
                )

    def test_all_frontend_ts_files_have_multiline_header_and_feature_links(self) -> None:
        ts_files = _iter_frontend_ts_files()
        self.assertGreater(len(ts_files), 0)

        for path in ts_files:
            rel = path.relative_to(REPO_ROOT).as_posix()
            block, refs = _extract_jsdoc_header_refs(path)
            lines = block.splitlines()
            self.assertGreaterEqual(len(lines), 4, f"{rel} 顶部 JSDoc 注释必须为多行。")
            for line_no, line in enumerate(lines, start=1):
                self.assertLessEqual(
                    len(line),
                    100,
                    f"{rel} 顶部 JSDoc 第 {line_no} 行超过 100 字符: {line}",
                )
            self.assertIn("核心功能与职责：", block, f"{rel} 缺少 `核心功能与职责：` 段落。")
            self.assertIn("关联功能文档：", block, f"{rel} 缺少 `关联功能文档：` 段落。")
            self.assertGreaterEqual(len(refs), 1, f"{rel} 至少需关联 1 份 features/NN-*.md 文档。")
            for ref in refs:
                self.assertTrue(
                    (REPO_ROOT / ref).is_file(),
                    f"{rel} 引用了不存在的功能文档: {ref}",
                )

    def test_feature_docs_code_links_exist(self) -> None:
        tracked_code = {
            p.relative_to(REPO_ROOT).as_posix()
            for p in (_iter_python_code_files() + _iter_frontend_ts_files())
        }
        feature_docs = sorted(
            p for p in FEATURES_DIR.glob("*.md") if p.name != "README.md"
        )
        for doc_path in feature_docs:
            code_paths = _extract_section_4_code_paths(doc_path)
            self.assertGreaterEqual(
                len(code_paths),
                1,
                f"{doc_path.name} 第 4 节关联代码文件清单不能为空。",
            )
            self.assertEqual(
                len(code_paths),
                len(set(code_paths)),
                f"{doc_path.name} 第 4 节存在重复的代码文件条目。",
            )
            for code_rel in code_paths:
                self.assertTrue(
                    (REPO_ROOT / code_rel).is_file(),
                    f"{doc_path.name} 第 4 节引用了不存在的文件: {code_rel}",
                )
                self.assertIn(
                    code_rel,
                    tracked_code,
                    f"{doc_path.name} 引用的文件不在受控代码范围内: {code_rel}",
                )

    def test_bidirectional_code_and_feature_doc_symmetry(self) -> None:
        header_pairs: set[tuple[str, str]] = set()
        for path in _iter_python_code_files():
            rel = path.relative_to(REPO_ROOT).as_posix()
            _, refs = _extract_python_header_refs(path)
            for ref in refs:
                header_pairs.add((rel, ref))
        for path in _iter_frontend_ts_files():
            rel = path.relative_to(REPO_ROOT).as_posix()
            _, refs = _extract_jsdoc_header_refs(path)
            for ref in refs:
                header_pairs.add((rel, ref))

        doc_pairs: set[tuple[str, str]] = set()
        for doc_path in sorted(p for p in FEATURES_DIR.glob("*.md") if p.name != "README.md"):
            doc_rel = doc_path.relative_to(REPO_ROOT).as_posix()
            for code_rel in _extract_section_4_code_paths(doc_path):
                doc_pairs.add((code_rel, doc_rel))

        missing_in_docs = sorted(header_pairs - doc_pairs)
        missing_in_headers = sorted(doc_pairs - header_pairs)
        self.assertEqual(
            missing_in_docs,
            [],
            f"代码头声明了关联但功能文档第 4 节未登记: {missing_in_docs}",
        )
        self.assertEqual(
            missing_in_headers,
            [],
            f"功能文档第 4 节登记了但代码头未声明关联: {missing_in_headers}",
        )


if __name__ == "__main__":
    unittest.main()
