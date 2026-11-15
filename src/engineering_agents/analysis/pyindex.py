"""Static index of a Python repository: symbols, imports, references, test map, and a lexical file ranking.

This is the "repository analysis without RAG" part: everything comes from the AST and the file tree, nothing is
embedded or retrieved semantically. It is deterministic and cheap, so it runs before any LLM call and its file ranking
is also measured on its own (localization recall).
"""

from __future__ import annotations

import ast
import math
import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}")
URL_PATH = re.compile(r"(?<![\w.])/[a-z0-9_\-{}/.]+[a-z0-9}]", re.IGNORECASE)
STOP = {
    "the",
    "and",
    "for",
    "with",
    "that",
    "this",
    "from",
    "are",
    "was",
    "but",
    "not",
    "you",
    "our",
    "all",
    "any",
    "can",
    "has",
    "have",
    "should",
    "must",
    "when",
    "then",
    "than",
    "into",
    "out",
    "get",
    "set",
    "add",
    "new",
    "use",
    "also",
    "only",
    "make",
    "made",
    "does",
    "same",
    "stay",
    "keep",
    "every",
    "other",
    "each",
    "more",
    "one",
    "two",
    "its",
    "they",
    "their",
    "there",
    "here",
    "what",
    "which",
    "who",
    "will",
    "would",
    "please",
    "test",
    "tests",
    "file",
    "code",
    "none",
}


@dataclass(frozen=True)
class Symbol:
    name: str
    qualname: str
    kind: str
    file: str
    line: int
    end_line: int
    signature: str
    doc: str = ""


@dataclass
class FileInfo:
    path: str
    module: str
    is_test: bool
    symbols: list[Symbol] = field(default_factory=list)
    imports: set[str] = field(default_factory=set)
    routes: list[str] = field(default_factory=list)
    words: dict[str, int] = field(default_factory=dict)
    parse_error: str = ""


def module_name(path: str) -> str:
    parts = Path(path).with_suffix("").parts
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    try:
        args = ast.unparse(node.args)
    except Exception:  # noqa: BLE001 - unparse of odd syntax
        args = "..."
    returns = f" -> {ast.unparse(node.returns)}" if node.returns is not None else ""
    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    return f"{prefix} {node.name}({args}){returns}"


def outline_source(source: str, path: str = "<string>") -> list[Symbol]:
    tree = ast.parse(source, filename=path)
    symbols: list[Symbol] = []

    def visit(body: list[ast.stmt], prefix: str, in_class: bool) -> None:
        for node in body:
            if isinstance(node, ast.ClassDef):
                bases = ", ".join(ast.unparse(b) for b in node.bases)
                qual = f"{prefix}{node.name}"
                symbols.append(
                    Symbol(
                        node.name,
                        qual,
                        "class",
                        path,
                        node.lineno,
                        node.end_lineno or node.lineno,
                        f"class {node.name}({bases})" if bases else f"class {node.name}",
                        (ast.get_docstring(node) or "").split("\n")[0],
                    )
                )
                visit(node.body, f"{qual}.", True)
            elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                qual = f"{prefix}{node.name}"
                symbols.append(
                    Symbol(
                        node.name,
                        qual,
                        "method" if in_class else "function",
                        path,
                        node.lineno,
                        node.end_lineno or node.lineno,
                        _signature(node),
                        (ast.get_docstring(node) or "").split("\n")[0],
                    )
                )
            elif isinstance(node, ast.Assign) and not in_class and prefix == "":
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id.isupper():
                        symbols.append(
                            Symbol(
                                target.id,
                                target.id,
                                "constant",
                                path,
                                node.lineno,
                                node.end_lineno or node.lineno,
                                target.id,
                            )
                        )

    visit(tree.body, "", False)
    return symbols


def _imports(tree: ast.AST, module: str, is_package: bool) -> set[str]:
    found: set[str] = set()
    package_parts = module.split(".") if is_package else module.split(".")[:-1]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package_parts[: len(package_parts) - (node.level - 1)] if node.level > 1 else package_parts
                prefix = ".".join(base)
                target = f"{prefix}.{node.module}" if node.module else prefix
            else:
                target = node.module or ""
            if target:
                found.add(target)
                found.update(f"{target}.{alias.name}" for alias in node.names)
    return found


def _routes(tree: ast.AST) -> list[str]:
    routes = []
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            for deco in node.decorator_list:
                if isinstance(deco, ast.Call) and deco.args and isinstance(deco.args[0], ast.Constant):
                    value = deco.args[0].value
                    if isinstance(value, str) and (value.startswith("/") or value == ""):
                        routes.append(value)
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "APIRouter":
            for kw in node.keywords:
                if kw.arg == "prefix" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                    routes.append(f"prefix:{kw.value.value}")
    return routes


def _words(text: str) -> dict[str, int]:
    counts: dict[str, int] = defaultdict(int)
    for match in WORD.finditer(text):
        for part in re.split(r"_|(?<=[a-z])(?=[A-Z])", match.group(0)):
            word = part.lower()
            if len(word) >= 3 and word not in STOP:
                counts[word] += 1
    return dict(counts)


class RepoIndex:
    def __init__(self, files: dict[str, str]) -> None:
        self.files: dict[str, FileInfo] = {}
        for path, source in sorted(files.items()):
            if not path.endswith(".py"):
                continue
            module = module_name(path)
            info = FileInfo(path=path, module=module, is_test=is_test_file(path))
            try:
                tree = ast.parse(source, filename=path)
                info.symbols = outline_source(source, path)
                info.imports = _imports(tree, module, path.endswith("__init__.py"))
                info.routes = _routes(tree)
            except SyntaxError as exc:
                info.parse_error = f"{exc.msg} (line {exc.lineno})"
            info.words = _words(source)
            self.files[path] = info
        self.modules = {info.module: path for path, info in self.files.items()}

    @classmethod
    def from_directory(cls, root: Path) -> RepoIndex:
        files = {}
        for path in root.rglob("*.py"):
            rel = path.relative_to(root).as_posix()
            if any(part.startswith(".") or part == "__pycache__" for part in Path(rel).parts):
                continue
            files[rel] = path.read_text(encoding="utf-8", errors="replace")
        return cls(files)

    # -- queries -------------------------------------------------------------------------------------------------

    def find_symbol(self, name: str) -> list[Symbol]:
        short = name.split(".")[-1]
        return [s for info in self.files.values() for s in info.symbols if s.name == short or s.qualname == name]

    def importers(self, module: str) -> list[str]:
        prefix = module + "."
        return sorted(
            path
            for path, info in self.files.items()
            if any(imp == module or imp.startswith(prefix) for imp in info.imports)
        )

    def tests_for(self, changed: list[str], depth: int = 2) -> list[str]:
        """Test files that import a changed module, directly or through up to ``depth`` intermediate modules."""
        frontier = {module_name(p) for p in changed if p.endswith(".py")}
        seen = set(frontier)
        tests: set[str] = {p for p in changed if is_test_file(p)}
        for _ in range(depth + 1):
            next_frontier: set[str] = set()
            for module in frontier:
                for importer in self.importers(module):
                    info = self.files[importer]
                    if info.is_test:
                        tests.add(importer)
                    elif info.module not in seen:
                        seen.add(info.module)
                        next_frontier.add(info.module)
            frontier = next_frontier
        return sorted(tests)

    def packages(self) -> list[str]:
        tops = {p.split("/")[0] for p in self.files if "/" in p and p.endswith("__init__.py")}
        return sorted(t for t in tops if t not in ("tests", "test", "migrations", "docs"))

    def rank(self, issue: str, limit: int = 10) -> list[tuple[str, float, str]]:
        """Lexical relevance of source files to an issue: path, symbol, route and content matches."""
        issue_words = _words(issue)
        url_paths = {u.rstrip(".").lower() for u in URL_PATH.findall(issue)}
        idents = {m.group(0) for m in re.finditer(r"`([^`]+)`", issue)}
        n_files = max(1, len(self.files))
        doc_freq: dict[str, int] = defaultdict(int)
        for info in self.files.values():
            for word in info.words:
                doc_freq[word] += 1
        results = []
        for path, info in self.files.items():
            if info.is_test or path.startswith(("migrations/", "docs/")):
                continue
            score = 0.0
            reasons = []
            path_words = set(_words(path.replace("/", " ")))
            for word in issue_words:
                idf = math.log(1 + n_files / (1 + doc_freq.get(word, 0)))
                if word in path_words:
                    score += 3 * idf
                    reasons.append(f"path:{word}")
                if any(word in _words(s.name) for s in info.symbols):
                    score += 2 * idf
                    reasons.append(f"symbol:{word}")
                if word in info.words:
                    score += idf * min(3.0, 1 + math.log(info.words[word]))
            prefixes = [r.removeprefix("prefix:") for r in info.routes if r.startswith("prefix:")]
            full_routes = {
                (p + r).lower() for p in (prefixes or [""]) for r in info.routes if not r.startswith("prefix:")
            }
            for url in url_paths:
                if any(
                    route and (url == route or url.startswith(route + "/") or route.startswith(url))
                    for route in full_routes
                ):
                    score += 12
                    reasons.append(f"route:{url}")
            for ident in idents:
                if any(s.name == ident or s.qualname == ident for s in info.symbols) or ident in path:
                    score += 8
                    reasons.append(f"named:{ident}")
            if score > 0:
                results.append((path, round(score, 2), ", ".join(dict.fromkeys(reasons))[:200]))
        results.sort(key=lambda r: (-r[1], r[0]))
        return results[:limit]


def is_test_file(path: str) -> bool:
    name = Path(path).name
    return path.startswith("tests/") or "/tests/" in path or name.startswith("test_") or name == "conftest.py"


def references(files: dict[str, str], name: str, limit: int = 60) -> list[tuple[str, int, str]]:
    """Lines where ``name`` is used as an identifier or attribute (AST based, so strings and comments are skipped)."""
    short = name.split(".")[-1]
    hits: list[tuple[str, int, str]] = []
    for path, source in sorted(files.items()):
        if not path.endswith(".py"):
            continue
        try:
            tree = ast.parse(source)
        except SyntaxError:
            continue
        lines = source.splitlines()
        seen: set[int] = set()
        for node in ast.walk(tree):
            line = 0
            if (isinstance(node, ast.Name) and node.id == short) or (
                isinstance(node, ast.Attribute) and node.attr == short
            ):
                line = node.lineno
            elif isinstance(node, ast.alias) and (node.name.split(".")[-1] == short or node.asname == short):
                line = node.lineno
            elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) and node.name == short:
                line = node.lineno
            if line and line not in seen:
                seen.add(line)
                hits.append((path, line, lines[line - 1].strip() if line <= len(lines) else ""))
        if len(hits) >= limit:
            break
    return sorted(hits)[:limit]
