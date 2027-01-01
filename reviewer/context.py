"""Select source evidence from related hunks and pinned Python files."""

import ast
import keyword
import re
from collections import Counter, defaultdict
from dataclasses import dataclass

from .diff import size
from .models import DiffChunk

IDENTIFIER = re.compile(r"[A-Za-z_]\w*")
MEMBER = re.compile(r"\.(\w+)")
RESET = re.compile(r"\bself\.(\w+)\s*=\s*None\b")
COMMON = set(keyword.kwlist) | {"self", "cls", "def", "str", "int", "type", "return", "getattr", "isinstance"}


def identifiers(text: str) -> set[str]:
    return {word for word in IDENTIFIER.findall(text) if len(word) > 2 and word not in COMMON}


@dataclass(frozen=True)
class SourceExcerpt:
    path: str
    start: int
    name: str
    symbol: str
    text: str
    terms: set[str]


class ReviewContext:
    def __init__(self, chunks: list[DiffChunk], source: dict[str, str]):
        self.chunks = chunks
        self.excerpts = []
        self.modules = {}
        self.imports = defaultdict(list)
        self.reads = defaultdict(list)
        self.file_terms: dict[str, set[str]] = {}
        for chunk in chunks:
            terms = self.file_terms.setdefault(chunk.file_path, set())
            for line in chunk.lines:
                if line.kind != " ":
                    terms.update(identifiers(line.text))
        for path, text in sorted(source.items()):
            if not path.endswith(".py"):
                continue
            try:
                tree = ast.parse(text)
            except (SyntaxError, ValueError, RecursionError):
                continue
            lines = text.splitlines()
            self.modules[path] = (tree, lines)
            classes = [node for node in ast.walk(tree) if isinstance(node, ast.ClassDef)]
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module:
                    for alias in node.names:
                        self.imports[path, alias.asname or alias.name].append((node, alias.name))
                if (isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load)
                        and isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Name)):
                    self.reads[path, node.lineno].append(node)
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                owner = next((owner for owner in reversed(classes) if node in owner.body), None)
                symbol = f"{owner.name}.{node.name}" if owner else node.name
                for start in range(node.lineno, node.end_lineno + 1, 20):
                    snippet = "\n".join(lines[start - 1:min(start + 19, node.end_lineno)])
                    self.excerpts.append(SourceExcerpt(path, start, node.name, symbol, snippet, identifiers(snippet)))
        self.frequency = Counter(term for excerpt in self.excerpts for term in excerpt.terms)

    def factory_evidence(self, chunk: DiffChunk):
        """Resolve direct factory().member reads to local imports and provider classes."""
        if chunk.file_path not in self.modules:
            return
        reads = (node for line in chunk.lines if line.kind == "+"
                 for node in self.reads.get((chunk.file_path, line.new), ()))
        for node in reads:
            name = node.value.func.id
            imports = self.imports.get((chunk.file_path, name), ())
            if len(imports) != 1:
                continue
            statement, symbol = imports[0]
            module = statement.module.replace(".", "/") + ".py"
            if statement.level:
                module = "/".join(chunk.file_path.split("/")[:-statement.level] + [module])
            matches = [path for path in self.modules if path == module or path.endswith("/" + module)]
            if len(matches) != 1:
                continue
            path = matches[0]
            provider, lines = self.modules[path]
            factory = next((f for f in provider.body if isinstance(f, ast.FunctionDef)
                            and f.name == symbol), None)
            if not factory or factory.end_lineno - factory.lineno > 30:
                continue
            classes = []
            for cls in provider.body:
                if not isinstance(cls, ast.ClassDef):
                    continue
                methods = [m.name for m in cls.body if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))]
                writes = [n.lineno for n in ast.walk(cls) if isinstance(n, (ast.Name, ast.Attribute))
                          and isinstance(n.ctx, ast.Store)
                          and ((isinstance(n, ast.Name) and n.id == node.attr) or
                               (isinstance(n, ast.Attribute) and n.attr == node.attr))
                          ]
                classes.append({"line": cls.lineno, "declaration": lines[cls.lineno-1].strip(),
                                "methods": methods[:20], "member_writes": writes[:5]})
            yield {"path": path, "access_line": node.lineno, "member": node.attr,
                   "factory": "\n".join(lines[factory.lineno-1:factory.end_lineno]),
                   "class_outline": classes[:12]}

    def evidence(self, index: int) -> list[dict]:
        chunk = self.chunks[index]
        evidence = []
        used = 0

        def append(item: dict, budget: int) -> None:
            nonlocal used
            weight = size(item) + 1
            if used + weight <= budget:
                evidence.append(item)
                used += weight

        for item in self.factory_evidence(chunk):
            append(item, 2600)

        related = [
            (abs(index - position), other)
            for position, other in enumerate(self.chunks[max(0, index - 4):index + 5], max(0, index - 4))
            if other is not chunk and other.file_path == chunk.file_path
        ]
        for _, other in sorted(related, key=lambda entry: (entry[1].hunk != chunk.hunk, entry[0]))[:3]:
            text = "\n".join(
                f"{line.kind}{line.old or ''}/{line.new or ''} {line.text}" for line in other.lines
            )
            append({"path": other.file_path, "diff": text}, 2300)

        chunk_text = "\n".join(line.text for line in chunk.lines)
        terms = identifiers(chunk_text)
        members = set(MEMBER.findall("\n".join(line.text for line in chunk.lines if line.kind == "+")))
        file_terms = self.file_terms[chunk.file_path]

        def rank(excerpt: SourceExcerpt) -> float:
            definition = 12 if excerpt.name in members and excerpt.text.lstrip().startswith("def ") else 0
            if definition and not re.search(rf"\.{re.escape(excerpt.name)}\s*\(", chunk_text):
                definition += 8
            resets = set(RESET.findall(excerpt.text)) & file_terms
            cleanup = 22 if resets else 0
            return definition + cleanup + sum(
                (3 if term in terms else 1) / self.frequency[term] ** 0.5
                for term in excerpt.terms & file_terms
            )

        # Prioritize related definitions in other modules, where ordinary hunk context cannot reach.
        remote = [excerpt for excerpt in self.excerpts if excerpt.path != chunk.file_path]
        same_file = [excerpt for excerpt in self.excerpts if excerpt.path == chunk.file_path]
        for group in (remote, same_file):
            for excerpt in sorted(group, key=rank, reverse=True)[:2]:
                if rank(excerpt) > 0:
                    append({"path": excerpt.path, "start_line": excerpt.start,
                            "symbol": excerpt.symbol, "source": excerpt.text}, 4500)
        return evidence
