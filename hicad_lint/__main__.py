import argparse
import ctypes
import importlib.metadata
import os
import re
import sys
from dataclasses import dataclass

from tree_sitter import Language, Parser

DEFAULT_LANGUAGE_PATH = os.environ.get(
    "HICAD_TS_LIB",
    os.path.abspath(
        os.path.join(
            os.path.dirname(__file__),
            "..",
            "tree-sitter-hicad",
            "build",
            "hicad.dll",
        )
    ),
)

LANGUAGE_NAME = "hicad"
HICAD_MAC_ENCODING = "latin1"

ARITHMETIC_FUNCTION_NAMES = [
    "LOG10",
    "ACOS",
    "AINT",
    "ASIN",
    "ATAN",
    "COSH",
    "NINT",
    "SINH",
    "SQRT",
    "TANH",
    "ABS",
    "ARC",
    "COS",
    "EXP",
    "GRD",
    "LOG",
    "SIG",
    "SIN",
    "SQR",
    "TAN",
]

POINT_SPLIT_FUNCTION_RE = re.compile(
    r"(?i)(^|[^A-Za-z0-9_])("
    + "|".join(re.escape(name) for name in ARITHMETIC_FUNCTION_NAMES)
    + r")$"
)

COMMENT_NODE_TYPES = frozenset({"comment", "line_comment"})
CONTROL_FLOW_NODE_TYPES = frozenset({"while_loop", "for_loop", "repeat_loop"})
POINT_OPTION_NODE_TYPES = frozenset(
    {"point_2p_option", "point_opt_option", "point_a_option"}
)
DEPRECATED_KEYWORDS = frozenset({"DBEIN", "DBAUS"})

KEYWORD_NODE_TYPES = frozenset(
    {
        "if_kw",
        "then_kw",
        "else_kw",
        "ifend_kw",
        "for_kw",
        "to_kw",
        "next_kw",
        "while_kw",
        "whend_kw",
        "repeat_kw",
        "until_kw",
        "wait_kw",
        "warte_kw",
        "echo_kw",
        "vai_kw",
        "var_kw",
        "pfd_kw",
        "del_kw",
        "wert_kw",
        "option_kw",
        "input_kw",
        "open_kw",
        "close_kw",
        "output_kw",
        "copy_kw",
        "mkdir_kw",
        "goto_kw",
        "point_kw",
        "distance_kw",
        "angle_kw",
    }
)

KEYWORD_LIKE_NODE_TYPES = frozenset(
    {
        "logical_op",
        "logical_var",
        "flow_args",
        "scalar_in",
        "arithmetic_func",
        "function_c",
        "guidance_noarg",
        "esc_statement",
    }
)


@dataclass(frozen=True)
class LoopSpec:
    ignored_nodes: frozenset[str]
    keyword_node: str
    message: str


LOOP_SPECS = {
    "while_loop": LoopSpec(
        ignored_nodes=frozenset({"while_kw", "logical_expression", "whend_kw"}),
        keyword_node="while_kw",
        message="Empty WHILE loop",
    ),
    "for_loop": LoopSpec(
        ignored_nodes=frozenset(
            {"for_kw", "for_header", "for_end", "to_kw", "next_kw"}
        ),
        keyword_node="for_header",
        message="Empty FOR loop",
    ),
    "repeat_loop": LoopSpec(
        ignored_nodes=frozenset({"repeat_kw", "until_kw", "logical_expression"}),
        keyword_node="repeat_kw",
        message="Empty REPEAT loop",
    ),
}

_LIB_HANDLE = None
_parser = None


@dataclass
class LintMessage:
    line: int
    col: int
    severity: str
    message: str

    def __str__(self) -> str:
        return f"{self.line}:{max(1, self.col)}: {self.severity}: {self.message}"


@dataclass
class AstLintContext:
    source_bytes: bytes
    messages: list[LintMessage]
    errors_only: bool = False
    max_condition_depth: int = 6


@dataclass(frozen=True)
class WalkState:
    node: object
    condition_depth: int
    inside_broken_subtree: bool
    exiting: bool


def point_to_line_col(point):
    if hasattr(point, "row") and hasattr(point, "column"):
        return point.row + 1, point.column + 1
    return point[0] + 1, point[1] + 1


def node_text(node, source_bytes: bytes) -> str:
    return source_bytes[node.start_byte : node.end_byte].decode(
        HICAD_MAC_ENCODING,
        errors="replace",
    )


def node_key(node) -> tuple:
    return (
        node.start_byte,
        node.end_byte,
        node.type,
        node.is_named,
        node.is_missing,
    )


def first_direct_child(node, node_type: str):
    return next(
        (child for child in node.children if child.type == node_type),
        None,
    )


def append_node_message(
    context: AstLintContext,
    node,
    severity: str,
    message: str,
) -> None:
    line, col = point_to_line_col(node.start_point)
    context.messages.append(LintMessage(line, col, severity, message))


def load_language_parser(lib_path: str) -> Parser:
    global _LIB_HANDLE, _parser

    if _parser is not None:
        return _parser

    if not os.path.exists(lib_path):
        raise FileNotFoundError(f"Tree-sitter parser library not found: {lib_path}")

    _LIB_HANDLE = ctypes.CDLL(lib_path)
    symbol_name = f"tree_sitter_{LANGUAGE_NAME}"

    try:
        language_function = getattr(_LIB_HANDLE, symbol_name)
    except AttributeError as exc:
        raise RuntimeError(
            f"Parser DLL does not export symbol '{symbol_name}'"
        ) from exc

    language_function.restype = ctypes.c_void_p
    language_ptr = language_function()

    if not language_ptr:
        raise RuntimeError("Failed to get Tree-sitter language pointer")

    py_capsule_new = ctypes.pythonapi.PyCapsule_New
    py_capsule_new.restype = ctypes.py_object
    py_capsule_new.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_void_p]

    capsule = py_capsule_new(
        language_ptr,
        b"tree_sitter.Language",
        None,
    )

    language = Language(capsule)
    _parser = Parser(language)
    return _parser


def validate_encoding(source_bytes: bytes) -> None:
    if source_bytes.startswith(b"\xff\xfe"):
        raise ValueError("Unsupported encoding UTF-16 LE. Expected ANSI/Latin-1.")
    if source_bytes.startswith(b"\xfe\xff"):
        raise ValueError("Unsupported encoding UTF-16 BE. Expected ANSI/Latin-1.")
    if source_bytes.startswith(b"\xef\xbb\xbf"):
        raise ValueError("Unsupported encoding UTF-8 with BOM. Expected ANSI/Latin-1.")


def check_trailing_whitespace(
    source: str,
    messages: list[LintMessage],
) -> None:
    for line_no, line in enumerate(source.splitlines(), start=1):
        stripped = line.rstrip(" \t")
        if stripped != line:
            messages.append(
                LintMessage(
                    line=line_no,
                    col=len(stripped) + 1,
                    severity="warning",
                    message="Trailing whitespace",
                )
            )


def check_bad_whitespace(
    source_bytes: bytes,
    messages: list[LintMessage],
) -> None:
    for line_no, line in enumerate(source_bytes.splitlines(), start=1):
        try:
            col = line.index(b"\t") + 1
        except ValueError:
            continue

        messages.append(
            LintMessage(
                line=line_no,
                col=col,
                severity="error",
                message="Tabs have to be spaces",
            )
        )


def check_parse_error_node(node, context: AstLintContext) -> None:
    if node.type == "ERROR":
        append_node_message(context, node, "error", "Parse error")

    if node.is_missing:
        append_node_message(
            context,
            node,
            "error",
            f"Missing syntax node: {node.type}",
        )


def check_condition_depth_node(
    node,
    condition_depth: int,
    context: AstLintContext,
) -> None:
    if node.type != "condition":
        return

    if condition_depth <= context.max_condition_depth:
        return

    append_node_message(
        context,
        node,
        "error",
        (
            f"Conditions nested deeper than {context.max_condition_depth} "
            f"levels: depth={condition_depth}"
        ),
    )


def check_keyword_casing_node(node, context: AstLintContext) -> None:
    if node.type not in KEYWORD_NODE_TYPES and node.type not in KEYWORD_LIKE_NODE_TYPES:
        return

    text = node_text(node, context.source_bytes)
    if text == text.upper():
        return

    append_node_message(
        context,
        node,
        "warning",
        f"Keyword should be uppercase: {text} -> {text.upper()}",
    )


def check_comment_casing_node(node, context: AstLintContext) -> None:
    if node.type not in COMMENT_NODE_TYPES:
        return

    text = node_text(node, context.source_bytes)
    first_three = text[:3]

    if first_three.lower() == "rem" and first_three != "REM":
        append_node_message(
            context,
            node,
            "warning",
            f"Comment keyword should be uppercase: {first_three} -> REM",
        )


def check_immediate_argument_node(node, context: AstLintContext) -> None:
    if node.type != "point_immediate_argument":
        return

    text = node_text(node, context.source_bytes)
    append_node_message(
        context,
        node,
        "warning",
        f"Point arguments should always be separated: {text}",
    )


def check_point_argument_pair(
    current_arg,
    next_arg,
    context: AstLintContext,
) -> None:
    current_raw = node_text(current_arg, context.source_bytes)
    current_text = current_raw.rstrip()
    next_text = node_text(next_arg, context.source_bytes).lstrip()
    match = POINT_SPLIT_FUNCTION_RE.search(current_text)

    if match is None or not next_text.startswith("("):
        return

    function_name = match.group(2)
    line, col = point_to_line_col(current_arg.start_point)
    leading_length = len(current_raw) - len(current_raw.lstrip(" \t"))
    function_offset = leading_length + match.start(2)

    context.messages.append(
        LintMessage(
            line=line,
            col=col + function_offset,
            severity="error",
            message=(
                "Whitespace between arithmetic function and '(' "
                f"in POINT argument: {function_name} (...). "
                f"Use {function_name}(...) instead."
            ),
        )
    )


def check_point_split_function_node(node, context: AstLintContext) -> None:
    if node.type not in POINT_OPTION_NODE_TYPES:
        return

    point_arguments = [
        child for child in node.children if child.type == "point_argument"
    ]

    for current_arg, next_arg in zip(point_arguments, point_arguments[1:]):
        check_point_argument_pair(current_arg, next_arg, context)


def check_deprecated_keyword_node(node, context: AstLintContext) -> None:
    if node.type != "guidance_noarg":
        return

    text = node_text(node, context.source_bytes)
    if text not in DEPRECATED_KEYWORDS:
        return

    append_node_message(
        context,
        node,
        "warning",
        f"Keyword might not be supported in newer HiCAD: {text}",
    )


def direct_child_has_type(node, node_type: str) -> bool:
    return any(child.type == node_type for child in node.children)


def check_empty_loop_node(
    node,
    context: AstLintContext,
    executable_by_node: dict[tuple, bool],
) -> None:
    spec = LOOP_SPECS.get(node.type)
    if spec is None:
        return

    body_children = [
        child for child in node.children if child.type not in spec.ignored_nodes
    ]

    if any(executable_by_node.get(node_key(child), False) for child in body_children):
        return

    keyword_node = first_direct_child(node, spec.keyword_node)
    append_node_message(
        context,
        keyword_node if keyword_node is not None else node,
        "warning",
        spec.message,
    )


def check_condition_alt_case(
    condition_node,
    alt_case_node,
    context: AstLintContext,
) -> None:
    else_kw_node = first_direct_child(alt_case_node, "else_kw")
    then_has_block = False
    else_has_block = False
    in_else_branch = False

    for child in alt_case_node.children:
        if child.type == "else_kw":
            in_else_branch = True
            continue
        if child.type == "ifend_kw":
            continue
        if child.type != "condition_block":
            continue

        if in_else_branch:
            else_has_block = True
        else:
            then_has_block = True

    if not then_has_block:
        then_kw_node = first_direct_child(condition_node, "then_kw")
        append_node_message(
            context,
            then_kw_node if then_kw_node is not None else condition_node,
            "warning",
            "Empty IF THEN block",
        )

    if not else_has_block:
        append_node_message(
            context,
            else_kw_node if else_kw_node is not None else alt_case_node,
            "warning",
            "Empty IF ELSE block",
        )


def check_empty_condition_node(node, context: AstLintContext) -> None:
    if node.type != "condition":
        return

    condition_alt_node = first_direct_child(node, "condition_alt")
    if condition_alt_node is None:
        return

    alt_case_node = first_direct_child(
        condition_alt_node,
        "condition_alt_case",
    )

    if alt_case_node is not None:
        check_condition_alt_case(node, alt_case_node, context)
        return

    if direct_child_has_type(condition_alt_node, "condition_block"):
        return

    then_kw_node = first_direct_child(node, "then_kw")
    append_node_message(
        context,
        then_kw_node if then_kw_node is not None else node,
        "warning",
        "Empty IF THEN block",
    )


def warn_sysvar_modification(
    node,
    action: str,
    context: AstLintContext,
) -> None:
    text = node_text(node, context.source_bytes)
    append_node_message(
        context,
        node,
        "warning",
        (
            f"{action} system variable {text}. "
            "System variables should usually not be modified directly."
        ),
    )


def nearest_relevant_ancestor(node):
    current = node.parent

    while current is not None:
        if current.type in {"num_definition", "assignment"}:
            return current
        current = current.parent

    return None


def check_sysvar_node(node, context: AstLintContext) -> None:
    if node.type != "num_special_sys_var":
        return

    ancestor = nearest_relevant_ancestor(node)
    if ancestor is None:
        return

    if ancestor.type == "num_definition":
        warn_sysvar_modification(node, "Assignment to", context)
        return

    if ancestor.type == "assignment" and direct_child_has_type(
        ancestor,
        "del_kw",
    ):
        warn_sysvar_modification(node, "Deletion of", context)


def calculate_executable_state(
    node,
    context: AstLintContext,
    executable_by_node: dict[tuple, bool],
) -> bool:
    if node.type in COMMENT_NODE_TYPES:
        return False
    if node.type == "ERROR" or node.is_missing:
        return False
    if not node.is_named:
        return False
    if node.type in CONTROL_FLOW_NODE_TYPES:
        return True
    if node.child_count == 0:
        return bool(node_text(node, context.source_bytes).strip())

    return any(
        executable_by_node.get(node_key(child), False) for child in node.children
    )


def run_enter_checks(
    node,
    condition_depth: int,
    broken: bool,
    context: AstLintContext,
) -> None:
    check_parse_error_node(node, context)

    if broken:
        return

    check_condition_depth_node(node, condition_depth, context)
    check_point_split_function_node(node, context)

    if context.errors_only:
        return

    check_keyword_casing_node(node, context)
    check_comment_casing_node(node, context)
    check_immediate_argument_node(node, context)
    check_deprecated_keyword_node(node, context)
    check_empty_condition_node(node, context)
    check_sysvar_node(node, context)


def run_exit_checks(
    node,
    broken: bool,
    context: AstLintContext,
    executable_by_node: dict[tuple, bool],
) -> None:
    executable_by_node[node_key(node)] = calculate_executable_state(
        node,
        context,
        executable_by_node,
    )

    if broken or context.errors_only:
        return

    check_empty_loop_node(node, context, executable_by_node)


def walk_ast(root, context: AstLintContext) -> None:
    executable_by_node: dict[tuple, bool] = {}
    stack = [WalkState(root, 0, False, False)]

    while stack:
        state = stack.pop()
        node = state.node
        is_broken_here = node.type == "ERROR" or node.is_missing
        broken = state.inside_broken_subtree or is_broken_here

        node_condition_depth = state.condition_depth
        if node.type == "condition":
            node_condition_depth += 1

        if state.exiting:
            run_exit_checks(node, broken, context, executable_by_node)
            continue

        run_enter_checks(node, node_condition_depth, broken, context)

        stack.append(
            WalkState(
                node=node,
                condition_depth=state.condition_depth,
                inside_broken_subtree=state.inside_broken_subtree,
                exiting=True,
            )
        )

        for child in reversed(node.children):
            stack.append(
                WalkState(
                    node=child,
                    condition_depth=node_condition_depth,
                    inside_broken_subtree=broken,
                    exiting=False,
                )
            )


def lint_source(
    source_bytes: bytes,
    lib_path: str,
    errors_only: bool = False,
) -> list[LintMessage]:
    parser = load_language_parser(lib_path)
    tree = parser.parse(source_bytes)
    root = tree.root_node

    source_text = source_bytes.decode(
        HICAD_MAC_ENCODING,
        errors="replace",
    )

    messages: list[LintMessage] = []
    context = AstLintContext(
        source_bytes=source_bytes,
        messages=messages,
        errors_only=errors_only,
        max_condition_depth=6,
    )

    walk_ast(root, context)
    check_bad_whitespace(source_bytes, messages)

    if not errors_only:
        check_trailing_whitespace(source_text, messages)

    messages.sort(
        key=lambda message: (
            message.line,
            message.col,
            0 if message.severity.lower() == "error" else 1,
            message.message,
        )
    )
    return messages


def lint_file(
    path: str,
    lib_path: str,
    errors_only: bool = False,
) -> list[LintMessage]:
    with open(path, "rb") as file_handle:
        source_bytes = file_handle.read()

    try:
        validate_encoding(source_bytes)
    except ValueError as exc:
        return [
            LintMessage(
                line=1,
                col=1,
                severity="error",
                message=str(exc),
            )
        ]

    return lint_source(
        source_bytes,
        lib_path,
        errors_only=errors_only,
    )


def main() -> None:
    argument_parser = argparse.ArgumentParser()
    argument_parser.add_argument("file", help="The file to be parsed")
    argument_parser.add_argument(
        "--ts-lib",
        default=DEFAULT_LANGUAGE_PATH,
        help="Path to the Tree-sitter parser library",
    )
    argument_parser.add_argument(
        "--errors-only",
        action="store_true",
        help="Only run error checks and skip warning-only checks",
    )
    version = importlib.metadata.version("hicad-lint")
    argument_parser.add_argument(
        "--version",
        action="version",
        version=version,
    )
    args = argument_parser.parse_args()

    try:
        messages = lint_file(
            args.file,
            args.ts_lib,
            errors_only=args.errors_only,
        )
    except Exception as exc:
        print(f"1:1: error: Linter crashed: {exc}")
        sys.exit(2)

    for message in messages:
        print(message)

    if any(message.severity.lower() == "error" for message in messages):
        sys.exit(1)

    sys.exit(0)


if __name__ == "__main__":
    main()
