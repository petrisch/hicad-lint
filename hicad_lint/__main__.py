import argparse
import traceback
import ctypes
import importlib.metadata
import os
import re
import sys
from dataclasses import dataclass

import tree_sitter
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

COMMENT_NODE_TYPES = frozenset(
    {
        "comment",
        "line_comment",
    }
)

POINT_OPTION_NODE_TYPES = frozenset(
    {
        "point_2p_option",
        "point_opt_option",
        "point_a_option",
    }
)

DEPRECATED_KEYWORDS = frozenset(
    {
        "DBEIN",
        "DBAUS",
    }
)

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
        ignored_nodes=frozenset(
            {
                "while_kw",
                "logical_expression",
                "whend_kw",
            }
        ),
        keyword_node="while_kw",
        message="Empty WHILE loop",
    ),
    "for_loop": LoopSpec(
        ignored_nodes=frozenset(
            {
                "for_kw",
                "for_header",
                "for_end",
                "to_kw",
                "next_kw",
            }
        ),
        keyword_node="for_header",
        message="Empty FOR loop",
    ),
    "repeat_loop": LoopSpec(
        ignored_nodes=frozenset(
            {
                "repeat_kw",
                "until_kw",
                "logical_expression",
            }
        ),
        keyword_node="repeat_kw",
        message="Empty REPEAT loop",
    ),
}


# Keep all native Tree-sitter objects alive.
_LIB_HANDLE = None
_LANGUAGE_CAPSULE = None
_LANGUAGE = None
_parser = None
_parser_lib_path = None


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
    tree: object
    source_bytes: bytes
    line_start_bytes: list[int]
    messages: list[LintMessage]
    errors_only: bool = False
    syntax_tree_has_errors: bool = False
    max_condition_depth: int = 6


@dataclass(frozen=True)
class WalkState:
    node: object
    condition_depth: int
    inside_broken_subtree: bool
    sysvar_action: str | None


def get_version() -> str:
    try:
        return importlib.metadata.version("hicad-lint")
    except importlib.metadata.PackageNotFoundError:
        return "development"


def point_row_column(point) -> tuple[int, int]:
    if hasattr(point, "row") and hasattr(point, "column"):
        return int(point.row), int(point.column)

    return int(point[0]), int(point[1])


def point_to_line_col(point) -> tuple[int, int]:
    row, column = point_row_column(point)
    return row + 1, column + 1


def build_line_start_bytes(
    source_bytes: bytes,
) -> list:
    """
    Store the byte offset at which each source line starts.

    The first line always starts at byte zero. Checking for LF also works
    with CRLF input because the next line begins immediately after LF.
    """
    line_starts: list[int] = [0]

    for index, byte_value in enumerate(source_bytes):
        if byte_value == 0x0A:
            line_starts.append(index + 1)

    return line_starts


def point_to_byte_offset(
    point,
    line_start_bytes: list[int],
    source_length: int,
) -> int:
    row, column = point_row_column(point)

    if row < 0:
        raise ValueError(
            f"Tree-sitter row must not be negative: row={row}, column={column}"
        )

    if column < 0:
        raise ValueError(
            f"Tree-sitter column must not be negative: row={row}, column={column}"
        )

    try:
        line_start = line_start_bytes[row]
    except IndexError as exc:
        raise ValueError(
            "Tree-sitter row is outside the source: "
            f"row={row}, column={column}, "
            f"known_lines={len(line_start_bytes)}"
        ) from exc

    offset = line_start + column

    if offset > source_length:
        raise ValueError(
            "Tree-sitter point is outside the source: "
            f"row={row}, column={column}, "
            f"line_start={line_start}, "
            f"offset={offset}, "
            f"source_length={source_length}"
        )

    return offset


def node_text(
    node,
    context: AstLintContext,
) -> str:
    source_length = len(context.source_bytes)

    try:
        start_byte = point_to_byte_offset(
            node.start_point,
            context.line_start_bytes,
            source_length,
        )
    except ValueError as exc:
        raise ValueError(f"Invalid start point for node {node.type}: {exc}") from exc

    try:
        end_byte = point_to_byte_offset(
            node.end_point,
            context.line_start_bytes,
            source_length,
        )
    except ValueError as exc:
        raise ValueError(f"Invalid end point for node {node.type}: {exc}") from exc

    if end_byte < start_byte:
        raise ValueError(
            "Invalid Tree-sitter node range: "
            f"type={node.type}, "
            f"start={start_byte}, "
            f"end={end_byte}"
        )

    return context.source_bytes[start_byte:end_byte].decode(
        HICAD_MAC_ENCODING,
        errors="replace",
    )


def first_direct_child(
    node,
    node_type: str,
):
    return next(
        (child for child in node.children if child.type == node_type),
        None,
    )


def direct_child_has_type(
    node,
    node_type: str,
) -> bool:
    return any(child.type == node_type for child in node.children)


def append_node_message(
    context: AstLintContext,
    node,
    severity: str,
    message: str,
) -> None:
    line, col = point_to_line_col(node.start_point)

    context.messages.append(
        LintMessage(
            line=line,
            col=col,
            severity=severity,
            message=message,
        )
    )


def validate_language_abi(
    language: Language,
) -> None:
    abi_version = int(language.abi_version)
    minimum_abi = tree_sitter.MIN_COMPATIBLE_LANGUAGE_VERSION
    maximum_abi = tree_sitter.LANGUAGE_VERSION

    if minimum_abi <= abi_version <= maximum_abi:
        return

    raise RuntimeError(
        "Incompatible Tree-sitter language ABI: "
        f"language={abi_version}, "
        f"supported={minimum_abi}..{maximum_abi}"
    )


def load_language_parser(
    lib_path: str,
) -> Parser:
    global _LIB_HANDLE
    global _LANGUAGE_CAPSULE
    global _LANGUAGE
    global _parser
    global _parser_lib_path

    normalized_path = os.path.abspath(lib_path)

    if _parser is not None:
        if _parser_lib_path != normalized_path:
            raise RuntimeError(
                "A different Tree-sitter parser library is already loaded: "
                f"{_parser_lib_path}"
            )

        return _parser

    if not os.path.exists(normalized_path):
        raise FileNotFoundError(
            f"Tree-sitter parser library not found: {normalized_path}"
        )

    _LIB_HANDLE = ctypes.CDLL(normalized_path)
    symbol_name = f"tree_sitter_{LANGUAGE_NAME}"

    try:
        language_function = getattr(
            _LIB_HANDLE,
            symbol_name,
        )
    except AttributeError as exc:
        raise RuntimeError(
            f"Parser DLL does not export symbol '{symbol_name}'"
        ) from exc

    language_function.argtypes = []
    language_function.restype = ctypes.c_void_p

    language_ptr = language_function()

    if not language_ptr:
        raise RuntimeError("Failed to get Tree-sitter language pointer")

    py_capsule_new = ctypes.pythonapi.PyCapsule_New
    py_capsule_new.restype = ctypes.py_object
    py_capsule_new.argtypes = [
        ctypes.c_void_p,
        ctypes.c_char_p,
        ctypes.c_void_p,
    ]

    _LANGUAGE_CAPSULE = py_capsule_new(
        language_ptr,
        b"tree_sitter.Language",
        None,
    )

    _LANGUAGE = Language(_LANGUAGE_CAPSULE)
    validate_language_abi(_LANGUAGE)

    _parser = Parser(_LANGUAGE)
    _parser_lib_path = normalized_path

    return _parser


def validate_encoding(
    source_bytes: bytes,
) -> None:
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
    for line_no, line in enumerate(
        source.splitlines(),
        start=1,
    ):
        stripped = line.rstrip(" \t")

        if stripped == line:
            continue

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
    for line_no, line in enumerate(
        source_bytes.splitlines(),
        start=1,
    ):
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


def check_parse_error_node(
    node,
    context: AstLintContext,
) -> None:
    if node.is_error:
        append_node_message(
            context,
            node,
            severity="error",
            message="Parse error",
        )

    if node.is_missing:
        append_node_message(
            context,
            node,
            severity="error",
            message=f"Missing syntax node: {node.type}",
        )


def check_condition_depth_node(
    node,
    condition_depth: int,
    context: AstLintContext,
) -> None:
    if condition_depth <= context.max_condition_depth:
        return

    append_node_message(
        context,
        node,
        severity="error",
        message=(
            "Conditions nested deeper than "
            f"{context.max_condition_depth} levels: "
            f"depth={condition_depth}"
        ),
    )


def check_keyword_casing_node(
    node,
    context: AstLintContext,
) -> None:
    text = node_text(node, context)

    if text == text.upper():
        return

    append_node_message(
        context,
        node,
        severity="warning",
        message=(f"Keyword should be uppercase: {text} -> {text.upper()}"),
    )


def check_comment_casing_node(
    node,
    context: AstLintContext,
) -> None:
    text = node_text(node, context)
    first_three = text[:3]

    if first_three.lower() != "rem":
        return

    if first_three == "REM":
        return

    append_node_message(
        context,
        node,
        severity="warning",
        message=(f"Comment keyword should be uppercase: {first_three} -> REM"),
    )


def check_immediate_argument_node(
    node,
    context: AstLintContext,
) -> None:
    text = node_text(node, context)

    append_node_message(
        context,
        node,
        severity="warning",
        message=(f"Point arguments should always be separated: {text}"),
    )


def check_point_argument_pair(
    current_arg,
    next_arg,
    context: AstLintContext,
) -> None:
    current_raw = node_text(
        current_arg,
        context,
    )
    current_text = current_raw.rstrip()

    next_text = node_text(
        next_arg,
        context,
    ).lstrip()

    match = POINT_SPLIT_FUNCTION_RE.search(current_text)

    if match is None:
        return

    if not next_text.startswith("("):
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


def check_point_split_function_node(
    node,
    context: AstLintContext,
) -> None:
    point_arguments = [
        child for child in node.children if child.type == "point_argument"
    ]

    for current_arg, next_arg in zip(
        point_arguments,
        point_arguments[1:],
    ):
        check_point_argument_pair(
            current_arg,
            next_arg,
            context,
        )


def check_deprecated_keyword_node(
    node,
    context: AstLintContext,
) -> None:
    text = node_text(node, context)

    if text not in DEPRECATED_KEYWORDS:
        return

    append_node_message(
        context,
        node,
        severity="warning",
        message=(f"Keyword might not be supported in newer HiCAD: {text}"),
    )


def is_loop_body_node(
    node,
    spec: LoopSpec,
) -> bool:
    if node.type in spec.ignored_nodes:
        return False

    if node.type in COMMENT_NODE_TYPES:
        return False

    if node.is_error or node.is_missing:
        return False

    return bool(node.is_named)


def check_empty_loop_node(
    node,
    context: AstLintContext,
) -> None:
    spec = LOOP_SPECS[node.type]

    has_body = any(is_loop_body_node(child, spec) for child in node.children)

    if has_body:
        return

    keyword_node = first_direct_child(
        node,
        spec.keyword_node,
    )

    append_node_message(
        context,
        (keyword_node if keyword_node is not None else node),
        severity="warning",
        message=spec.message,
    )


def check_condition_alt_case(
    condition_node,
    alt_case_node,
    context: AstLintContext,
) -> None:
    else_kw_node = first_direct_child(
        alt_case_node,
        "else_kw",
    )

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
        then_kw_node = first_direct_child(
            condition_node,
            "then_kw",
        )

        append_node_message(
            context,
            (then_kw_node if then_kw_node is not None else condition_node),
            severity="warning",
            message="Empty IF THEN block",
        )

    if not else_has_block:
        append_node_message(
            context,
            (else_kw_node if else_kw_node is not None else alt_case_node),
            severity="warning",
            message="Empty IF ELSE block",
        )


def check_empty_condition_node(
    node,
    context: AstLintContext,
) -> None:
    condition_alt_node = first_direct_child(
        node,
        "condition_alt",
    )

    # Inline IF GOTO has no condition_alt.
    if condition_alt_node is None:
        return

    alt_case_node = first_direct_child(
        condition_alt_node,
        "condition_alt_case",
    )

    if alt_case_node is not None:
        check_condition_alt_case(
            node,
            alt_case_node,
            context,
        )
        return

    if direct_child_has_type(
        condition_alt_node,
        "condition_block",
    ):
        return

    then_kw_node = first_direct_child(
        node,
        "then_kw",
    )

    append_node_message(
        context,
        (then_kw_node if then_kw_node is not None else node),
        severity="warning",
        message="Empty IF THEN block",
    )


def assignment_action_for_node(
    node,
) -> str | None:
    if node.type == "num_definition":
        return "Assignment to"

    if node.type != "assignment":
        return None

    has_delete_keyword = direct_child_has_type(
        node,
        "del_kw",
    )

    if has_delete_keyword:
        return "Deletion of"

    return None


def check_sysvar_node(
    node,
    sysvar_action: str | None,
    context: AstLintContext,
) -> None:
    if sysvar_action is None:
        return

    text = node_text(node, context)

    append_node_message(
        context,
        node,
        severity="warning",
        message=(
            f"{sysvar_action} system variable {text}. "
            "System variables should usually not be "
            "modified directly."
        ),
    )


def run_warning_checks(
    node,
    sysvar_action: str | None,
    context: AstLintContext,
) -> None:
    node_type = node.type

    if node_type in KEYWORD_NODE_TYPES or node_type in KEYWORD_LIKE_NODE_TYPES:
        check_keyword_casing_node(
            node,
            context,
        )

    if node_type in COMMENT_NODE_TYPES:
        check_comment_casing_node(
            node,
            context,
        )

    if node_type == "point_immediate_argument":
        check_immediate_argument_node(
            node,
            context,
        )

    if node_type == "guidance_noarg":
        check_deprecated_keyword_node(
            node,
            context,
        )

    if node_type in LOOP_SPECS:
        check_empty_loop_node(
            node,
            context,
        )

    if node_type == "condition":
        check_empty_condition_node(
            node,
            context,
        )

    if node_type == "num_special_sys_var":
        check_sysvar_node(
            node,
            sysvar_action,
            context,
        )


def run_node_checks(
    node,
    condition_depth: int,
    broken: bool,
    sysvar_action: str | None,
    context: AstLintContext,
) -> None:
    # Parse diagnostics must always run.
    check_parse_error_node(
        node,
        context,
    )

    if broken:
        return

    # Do not run AST semantic checks on a recovered syntax tree.
    #
    # Tree-sitter recovery can produce apparently valid sibling nodes whose
    # ranges or structure were affected by the preceding syntax error.
    if context.syntax_tree_has_errors:
        return

    if node.type == "condition":
        check_condition_depth_node(
            node,
            condition_depth,
            context,
        )

    if node.type in POINT_OPTION_NODE_TYPES:
        check_point_split_function_node(
            node,
            context,
        )

    if context.errors_only:
        return

    run_warning_checks(
        node,
        sysvar_action,
        context,
    )


def walk_ast(
    root,
    context: AstLintContext,
) -> None:
    stack = [
        WalkState(
            node=root,
            condition_depth=0,
            inside_broken_subtree=False,
            sysvar_action=None,
        )
    ]

    while stack:
        state = stack.pop()
        node = state.node

        broken = state.inside_broken_subtree or node.is_error or node.is_missing

        condition_depth = state.condition_depth

        if node.type == "condition":
            condition_depth += 1

        sysvar_action = state.sysvar_action
        node_sysvar_action = assignment_action_for_node(node)

        if node_sysvar_action is not None:
            sysvar_action = node_sysvar_action

        run_node_checks(
            node=node,
            condition_depth=condition_depth,
            broken=broken,
            sysvar_action=sysvar_action,
            context=context,
        )

        for child in reversed(node.children):
            stack.append(
                WalkState(
                    node=child,
                    condition_depth=condition_depth,
                    inside_broken_subtree=broken,
                    sysvar_action=sysvar_action,
                )
            )


def lint_source(source_bytes: bytes, lib_path: str, errors_only: bool = False) -> list:

    parser = load_language_parser(lib_path)
    tree = parser.parse(source_bytes)
    root = tree.root_node

    source_text = source_bytes.decode(
        HICAD_MAC_ENCODING,
        errors="replace",
    )

    line_start_bytes = build_line_start_bytes(source_bytes)

    messages: list[LintMessage] = []

    context = AstLintContext(
        tree=tree,
        source_bytes=source_bytes,
        line_start_bytes=line_start_bytes,
        messages=messages,
        errors_only=errors_only,
        syntax_tree_has_errors=root.has_error,
        max_condition_depth=6,
    )

    walk_ast(
        root,
        context,
    )

    check_bad_whitespace(
        source_bytes,
        messages,
    )

    if not errors_only:
        check_trailing_whitespace(
            source_text,
            messages,
        )

    messages.sort(
        key=lambda message: (
            message.line,
            message.col,
            (0 if message.severity.lower() == "error" else 1),
            message.message,
        )
    )

    return messages


def lint_file(
    path: str,
    lib_path: str,
    errors_only: bool = False,
) -> list:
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

    argument_parser.add_argument(
        "file",
        help="The file to be parsed",
    )

    argument_parser.add_argument(
        "--ts-lib",
        default=DEFAULT_LANGUAGE_PATH,
        help="Path to the Tree-sitter parser library",
    )

    argument_parser.add_argument(
        "--errors-only",
        action="store_true",
        help=("Only run error checks and skip warning-only checks"),
    )

    argument_parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {get_version()}",
    )

    args = argument_parser.parse_args()

    try:
        messages = lint_file(
            args.file,
            args.ts_lib,
            errors_only=args.errors_only,
        )
    except Exception as exc:
        traceback.print_exc()
        print(
            f"1:1: error: Linter crashed: {exc}",
            file=sys.stderr,
        )
        sys.exit(2)

    for message in messages:
        print(message)

    has_errors = any(message.severity.lower() == "error" for message in messages)

    if has_errors:
        sys.exit(1)

    sys.exit(0)


if __name__ == "__main__":
    main()
