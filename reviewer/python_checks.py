"""Conservative checks for Python test fixture binding and instance lifetimes."""

import ast
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import PurePosixPath
from textwrap import dedent

from .diff import PatchError, parse_patch
from .models import Category, DiffChunk, FilePatch, ReviewComment, Severity

Function = ast.FunctionDef | ast.AsyncFunctionDef
Report = Callable[[str, tuple[int, ...], str, str], None]


@dataclass(frozen=True)
class ClassSource:
    path: str
    node: ast.ClassDef
    methods: dict[str, Function]
    imports: dict[str, tuple[str, str]]


def member(node: ast.AST | None, owner: str) -> str | None:
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == owner:
        return node.attr
    return None


def assignments(node: ast.AST) -> Iterator[tuple[ast.Assign, ast.expr, ast.expr]]:
    for stmt in ast.walk(node):
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
            yield stmt, stmt.targets[0], stmt.value


def calls(node: ast.AST, name: str, arity: int) -> Iterator[ast.Call]:
    for call in ast.walk(node):
        if (isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
                and call.func.id == name and len(call.args) == arity and not call.keywords):
            yield call


def is_property(method: Function) -> bool:
    return any(isinstance(decorator, ast.Name) and decorator.id == "property"
               for decorator in method.decorator_list)


def fixture_binding_checks(classes: list[ClassSource], report: Report) -> None:
    receivers = {
        name for source in classes if source.node.name == "FixtureRequest"
        for name, method in source.methods.items()
        if is_property(method) and any(
            isinstance(lookup.args[1], ast.Constant) and lookup.args[1].value == "__self__"
            and isinstance(lookup.args[2], ast.Constant) and lookup.args[2].value is None
            for lookup in calls(method, "getattr", 3)
        )
    }
    if not receivers:
        return
    for source in classes:
        for method in source.methods.values():
            hooks = {
                target.id: value.value for _, target, value in assignments(method)
                if isinstance(target, ast.Name) and isinstance(value, ast.Constant)
                and value.value in ("setup_method", "teardown_method")
            }
            for fixture in method.body:
                if isinstance(fixture, ast.FunctionDef) and hooks and any(
                    isinstance(call.func, ast.Attribute) and any(
                        arg.arg == "func" and isinstance(arg.value, ast.Name)
                        and arg.value.id == fixture.name for arg in call.keywords
                    ) and any(
                        arg.arg == "autouse" and isinstance(arg.value, ast.Constant)
                        and arg.value.value is True for arg in call.keywords
                    ) for call in ast.walk(method) if isinstance(call, ast.Call)
                ):
                    check_fixture(source.path, fixture, hooks, receivers, report)


def check_fixture(
    path: str, fixture: ast.FunctionDef, hooks: dict[str, str], receivers: set[str], report: Report,
) -> None:
    params = fixture.args.posonlyargs + fixture.args.args
    if len(params) != 1 or any(isinstance(node, (ast.Try, ast.TryStar)) for node in ast.walk(fixture)):
        return
    assignments_in_fixture = list(assignments(fixture))
    for stmt, target, value in assignments_in_fixture:
        if not isinstance(target, ast.Name) or member(value, params[0].arg) not in receivers:
            continue
        receiver = target.id
        if any(isinstance(other, ast.Name) and other.id == receiver and assignment is not stmt
               for assignment, other, _ in assignments_in_fixture):
            continue
        if any(
            isinstance(node, (ast.If, ast.Assert)) and any(
                isinstance(name, ast.Name) and name.id == receiver for name in ast.walk(node.test)
            ) for node in ast.walk(fixture)
        ):
            continue
        for call in calls(fixture, "getattr", 2):
            obj, name = call.args
            if (call.lineno > stmt.lineno and isinstance(obj, ast.Name) and obj.id == receiver
                    and isinstance(name, ast.Name) and name.id in hooks):
                hook = hooks[name.id]
                report(path, (stmt.lineno, call.lineno), (
                    f"A staticmethod test with {hook} can raise AttributeError. "
                    f"The fixture derives the receiver from the function's __self__, which is absent "
                    f"for a staticmethod, and then resolves {hook} on None."
                ), (
                    "Resolve the per-test class instance from the collected item before binding the hook. "
                    "Cover a class with both a method hook and a staticmethod test."
                ))


def lifetime_checks(classes: list[ClassSource], report: Report) -> None:
    for child in classes:
        teardown = child.methods.get("teardown")
        if teardown is None or not any(
            isinstance(value, ast.Constant) and value.value is None and member(target, "self")
            for _, target, value in assignments(teardown)
        ):
            continue
        bases = {base.id for base in child.node.bases if isinstance(base, ast.Name)}
        for name in sorted(bases):
            imported = child.imports.get(name)
            if imported:
                module, base_name = imported
                module_parts = tuple(module.split("."))
                matches = [
                    source for source in classes if source.node.name == base_name
                    and PurePosixPath(source.path).with_suffix("").parts[-len(module_parts):] == module_parts
                ]
            else:
                matches = [source for source in classes if source.node.name == name and source.path == child.path]
            if len(matches) != 1:
                continue
            base = matches[0]
            for method in base.methods.values():
                if is_property(method) and method.name not in child.methods:
                    check_retained_property(base, child, method, teardown, report)


def check_retained_property(
    base: ClassSource, child: ClassSource, method: Function, teardown: Function, report: Report,
) -> None:
    runners = [node for name, node in child.methods.items() if name in {"setup", "runtest"}]
    if not any(member(node, "self") == method.name for runner in runners for node in ast.walk(runner)):
        return
    for stmt, target, value in assignments(method):
        field = member(target, "self")
        factory_name = member(value.func, "self") if isinstance(value, ast.Call) else None
        factory = child.methods.get(factory_name) if factory_name else None
        if not field or factory is None or not any(
            isinstance(node, ast.Return) and isinstance(node.value, ast.Call)
            and isinstance(node.value.func, ast.Attribute)
            and node.value.func.attr == "obj" and member(node.value.func.value, "self") == "parent"
            for node in ast.walk(factory)
        ):
            continue
        if not any(isinstance(node, ast.Return) and member(node.value, "self") == field
                   for node in ast.walk(method)):
            continue
        cleanup_methods = [teardown]
        if "teardown" in base.methods:
            cleanup_methods.append(base.methods["teardown"])
        if any(member(node, "self") == field for cleanup in cleanup_methods for node in ast.walk(cleanup)):
            continue
        report(base.path, (stmt.lineno,), (
            f"{child.node.name} retains the test instance after teardown. The inherited "
            f"{method.name} property caches the instance in {field}, and teardown clears "
            f"other state while leaving that strong reference alive."
        ), f"Clear self.{field} in {child.node.name}.teardown after the last use of the test instance.")


def check_python_sources(chunks: list[DiffChunk], sources: dict[str, str]) -> list[ReviewComment]:
    changed = {chunk.file_path for chunk in chunks}
    anchors = {(chunk.file_path, line.new) for chunk in chunks for line in chunk.lines if line.kind == "+"}
    if not (changed & sources.keys()):
        return []
    classes = []
    for path, source in sorted(sources.items()):
        if not path.endswith(".py"):
            continue
        try:
            tree = ast.parse(source)
        except (SyntaxError, ValueError, RecursionError):
            continue
        imports = {
            alias.asname or alias.name: (statement.module, alias.name)
            for statement in tree.body
            if isinstance(statement, ast.ImportFrom) and statement.module and statement.level == 0
            for alias in statement.names
        }
        classes.extend(
            ClassSource(path, node, {
                method.name: method for method in node.body if isinstance(method, Function)
            }, imports) for node in tree.body if isinstance(node, ast.ClassDef)
        )
    findings = {}

    def report(path: str, lines: tuple[int, ...], summary: str, fix: str) -> None:
        line = next((line for line in lines if (path, line) in anchors), None)
        if line is not None:
            findings.setdefault((path, line), ReviewComment(
                file_path=path, line_number=line, line_side="RIGHT", category=Category.LOGIC,
                severity=Severity.MEDIUM, issue_summary=summary, suggested_fix=fix,
            ))

    fixture_binding_checks(classes, report)
    lifetime_checks(classes, report)
    return list(findings.values())


def relocated_generated_imports(file: FilePatch) -> dict[int, str]:
    """Find imports relocated into a literal test module executed by the same test."""
    removed = {}
    inner_imports: set[str] = set()
    outer_names: set[str] = set()
    for _, hunk in parse_patch(file.patch):
        for line in hunk:
            match = re.fullmatch(r"import ([A-Za-z_]\w*)", line.text.strip())
            if line.kind == "-" and line.old is not None and match:
                removed[line.old] = match[1]
        text = dedent("\n".join(line.text for line in hunk if line.kind != "-")).strip()
        if not text:
            continue
        # A hunk can end on the signature of the next function.
        if text.endswith(":"):
            text += "\n" + " " * (len(text.splitlines()[-1]) - len(text.splitlines()[-1].lstrip()) + 4) + "pass"
        try:
            module = ast.parse(text)
        except (SyntaxError, ValueError, RecursionError):
            return {}
        outer_names.update(node.id for node in ast.walk(module) if isinstance(node, ast.Name))
        for test in module.body:
            if isinstance(test, Function) and test.name.startswith("test_"):
                inner_imports.update(generated_test_imports(test))
    return {line: name for line, name in removed.items() if name in inner_imports - outer_names}


def generated_test_imports(test: Function) -> set[str]:
    imports = set()
    generated: dict[str, set[str]] = {}
    for statement in test.body:
        call = statement.value if isinstance(statement, (ast.Expr, ast.Assign)) else None
        if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute):
            continue
        owner = call.func.value
        if not isinstance(owner, ast.Name) or owner.id != "pytester":
            continue
        if call.func.attr == "makepyfile" and len(call.args) == 1 and not call.keywords:
            literal = call.args[0]
            if not isinstance(literal, ast.Constant) or not isinstance(literal.value, str):
                continue
            try:
                source = ast.parse(dedent(literal.value))
            except (SyntaxError, ValueError, RecursionError):
                continue
            names = {
                node.id for node in ast.walk(source)
                if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
            }
            generated[owner.id] = {
                alias.name for node in source.body if isinstance(node, ast.Import)
                for alias in node.names if not alias.asname and alias.name in names
            }
        elif call.func.attr in {"runpytest", "runpytest_subprocess", "runpytest_inprocess"}:
            imports.update(generated.get(owner.id, set()))
    return imports


def filter_relocated_import_claims(comments: list[ReviewComment], files: list[FilePatch]) -> list[ReviewComment]:
    patch_by_path = {file.file_path: file for file in files if file.file_path.endswith(".py")}
    relocated = {}
    kept = []
    for comment in comments:
        path = comment.file_path
        if comment.category == Category.TEST and comment.line_side == "LEFT" and path in patch_by_path:
            if path not in relocated:
                try:
                    relocated[path] = relocated_generated_imports(patch_by_path[path])
                except PatchError:
                    relocated[path] = {}
            name = relocated[path].get(comment.line_number)
            if name and re.search(rf"\bimport\s+{re.escape(name)}\b", comment.issue_summary):
                continue
        kept.append(comment)
    return kept
