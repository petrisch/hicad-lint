import argparse
import ctypes
import importlib.metadata
import os
import re
import sys
from dataclasses import dataclass

from tree_sitter import Language, Parser

# Can be overridden from environment:
#   set HICAD_TS_LIB=C:\path\to\hicad.dll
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


COMMENT_NODES = {"comment"}

CONTROL_FLOW_NODES = {
    "while_loop",
    "for_loop",
    "repeat_loop",
}

LOOP_SPECS = {
    "while_loop": {
        "ignored_nodes": {
            "while_kw",
            "logical_expression",
            "whend_kw",
        },
        "keyword_node": "while_kw",
        "message": "Empty WHILE loop",
    },
    "for_loop": {
        "ignored_nodes": {
            "for_kw",
            "for_header",
            "for_end",
            "to_kw",
            "next_kw",
        },
        "keyword_node": "for_header",
        "message": "Empty FOR loop",
    },
    "repeat_loop": {
        "ignored_nodes": {
            "repeat_kw",
            "until_kw",
            "logical_expression",
        },
        "keyword_node": "repeat_kw",
        "message": "Empty REPEAT loop",
    },
}

POINT_SPLIT_FUNCTION_RE = re.compile(
    r"(?i)(^|[^A-Za-z0-9_])("
    + "|".join(re.escape(name) for name in ARITHMETIC_FUNCTION_NAMES)
    + r")$"
)

# Keep DLL alive globally.
# Important: if ctypes unloads/GCs it, the language pointer may become invalid.
_LIB_HANDLE = None


@dataclass
class LintMessage:
    line: int
    col: int
    severity: str  # "error" or "warning"
    message: str

    def __str__(self) -> str:
        col = max(1, self.col)
        return f"{self.line}:{col}: {self.severity}: {self.message}"


def point_to_line_col(point):
    if hasattr(point, "row") and hasattr(point, "column"):
        return point.row + 1, point.column + 1

    return point[0] + 1, point[1] + 1


def node_text(node, source_bytes: bytes) -> str:
    return source_bytes[node.start_byte : node.end_byte].decode(
        HICAD_MAC_ENCODING,
        errors="replace",
    )


_parser = None


def load_language_parser(lib_path: str) -> Parser:

    # caching
    global _parser
    if _parser is not None:
        return _parser

    global _LIB_HANDLE

    if not os.path.exists(lib_path):
        print(f"1:1: error: Tree-sitter parser library not found: {lib_path}")
        sys.exit(1)

    _LIB_HANDLE = ctypes.CDLL(lib_path)

    symbol_name = f"tree_sitter_{LANGUAGE_NAME}"

    try:
        language_function = getattr(_LIB_HANDLE, symbol_name)
    except AttributeError:
        print(f"1:1: error: Parser DLL does not export symbol '{symbol_name}'")
        sys.exit(1)

    language_function.restype = ctypes.c_void_p
    language_ptr = language_function()

    if not language_ptr:
        print("1:1: error: Failed to get Tree-sitter language pointer")
        sys.exit(1)

    PyCapsule_New = ctypes.pythonapi.PyCapsule_New
    PyCapsule_New.restype = ctypes.py_object
    PyCapsule_New.argtypes = [
        ctypes.c_void_p,
        ctypes.c_char_p,
        ctypes.c_void_p,
    ]

    capsule = PyCapsule_New(
        language_ptr,
        b"tree_sitter.Language",
        None,
    )

    language = Language(capsule)
    parser = Parser(language)
    _parser = parser

    return parser


def check_trailing_whitespace(source: str, messages: list[LintMessage]) -> None:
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


def collect_parse_errors(node, messages: list[LintMessage]) -> None:
    """
    Detect Tree-sitter ERROR nodes and missing nodes.
    """

    if node.is_error:
        line, col = point_to_line_col(node.start_point)
        messages.append(
            LintMessage(
                line=line,
                col=col,
                severity="error",
                message="Parse error",
            )
        )

    if node.is_missing:
        line, col = point_to_line_col(node.start_point)
        messages.append(
            LintMessage(
                line=line,
                col=col,
                severity="error",
                message=f"Missing syntax node: {node.type}",
            )
        )

    for child in node.children:
        collect_parse_errors(child, messages)


def check_lowercase_keywords(
    node, source_bytes: bytes, messages: list[LintMessage]
) -> None:
    """
    Detect lower/mixed-case keyword tokens via grammar nodes.

    This is better than regex because it avoids matching keywords inside:
    - comments
    - strings
    - arbitrary free text
    """

    keyword_node_names = {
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

    # Some keyword-like grammar nodes are not named *_kw.
    # Leaving comments for now, since its not a keyword yet
    keyword_like_node_names = {
        "logical_op",
        "logical_var",
        "flow_args",
        "scalar_in",
        "arithmetic_func",
        "function_c",
        "guidance_noarg",
        "esc_statement",
    }

    if node.type in keyword_node_names or node.type in keyword_like_node_names:
        text = node_text(node, source_bytes)

        if text != text.upper():
            line, col = point_to_line_col(node.start_point)
            messages.append(
                LintMessage(
                    line=line,
                    col=col,
                    severity="warning",
                    message=f"Keyword should be uppercase: {text} -> {text.upper()}",
                )
            )

    for child in node.children:
        check_lowercase_keywords(child, source_bytes, messages)


def check_comment_rem_casing(
    node,
    source_bytes: bytes,
    messages: list[LintMessage],
) -> None:
    """
    Check comment nodes only.

    If a comment starts with rem/Rem/rEm/etc., require the first
    three characters to be uppercase REM.

    This intentionally only checks text[0:3], so strings like "fremd"
    or text containing rem later in the comment are ignored.
    """

    comment_node_names = {
        # Adjust these to match your grammar
        "comment",
        "line_comment",
    }

    if node.type in comment_node_names:
        text = node_text(node, source_bytes)

        first_three = text[:3]

        if first_three.lower() == "rem" and first_three != "REM":
            line, col = point_to_line_col(node.start_point)
            messages.append(
                LintMessage(
                    line=line,
                    col=col,
                    severity="warning",
                    message=f"Comment keyword should be uppercase: {
                        first_three
                    } -> REM",
                )
            )

        # Important: do not recurse into comments.
        # A comment is already handled as a single linting domain.
        return

    for child in node.children:
        check_comment_rem_casing(child, source_bytes, messages)


def check_condition_depth(
    node,
    messages: list[LintMessage],
    depth: int = 0,
    max_depth: int = 6,
) -> None:
    """
    Detect IF nesting deeper than max_depth.
    We count named `condition` nodes.
    """

    current_depth = depth

    if node.type == "condition":
        current_depth += 1

        if current_depth > max_depth:
            line, col = point_to_line_col(node.start_point)
            messages.append(
                LintMessage(
                    line=line,
                    col=col,
                    severity="error",
                    message=(
                        f"Conditions nested deeper than {max_depth} "
                        f"levels: depth={current_depth}"
                    ),
                )
            )

    for child in node.children:
        check_condition_depth(
            child,
            messages,
            depth=current_depth,
            max_depth=max_depth,
        )


def check_immediate_argument(
    node,
    source_bytes: bytes,
    messages: list[LintMessage],
) -> None:
    """
    Check for point_immediate_argument.

    Stuff like: POINT A0 1 2
    is valid, but should be avoided.

    """
    if node.type == "point_immediate_argument":
        text = node_text(node, source_bytes)
        # first_three = text[:3]

        line, col = point_to_line_col(node.start_point)
        messages.append(
            LintMessage(
                line=line,
                col=col,
                severity="warning",
                message=f"Point arguments should always be separated: {text}",
            )
        )

        return

    for child in node.children:
        check_immediate_argument(child, source_bytes, messages)


def warn_at(node, messages: list[LintMessage], message: str) -> None:
    line, col = point_to_line_col(node.start_point)
    messages.append(
        LintMessage(
            line=line,
            col=col,
            severity="warning",
            message=message,
        )
    )


def node_has_executable_content(
    node,
    source_bytes: bytes,
) -> bool:
    if node.type in COMMENT_NODES:
        return False

    if not node.is_named:
        return False

    if node.type in CONTROL_FLOW_NODES:
        return True

    if node.child_count == 0:
        return bool(node_text(node, source_bytes).strip())

    return any(
        node_has_executable_content(child, source_bytes) for child in node.children
    )


def check_loop_node(
    node,
    source_bytes: bytes,
    messages: list[LintMessage],
) -> None:
    spec = LOOP_SPECS.get(node.type)

    if spec is None:
        return

    body_children = [
        child for child in node.children if child.type not in spec["ignored_nodes"]
    ]

    if any(node_has_executable_content(child, source_bytes) for child in body_children):
        return

    keyword_node = first_child(node, spec["keyword_node"])
    warn_at(
        keyword_node or node,
        messages,
        spec["message"],
    )


def check_empty_loops(
    node,
    source_bytes: bytes,
    messages: list[LintMessage],
) -> None:
    check_loop_node(node, source_bytes, messages)

    for child in node.children:
        check_empty_loops(child, source_bytes, messages)


def first_child(parent, node_type: str):
    return next(
        (child for child in parent.children if child.type == node_type),
        None,
    )


def warn_node(
    node,
    messages: list[LintMessage],
    message: str,
) -> None:
    line, col = point_to_line_col(node.start_point)
    messages.append(
        LintMessage(
            line=line,
            col=col,
            severity="warning",
            message=message,
        )
    )


def check_condition_alt_case(
    condition_node,
    alt_case_node,
    messages: list[LintMessage],
) -> None:
    else_kw = first_child(alt_case_node, "else_kw")

    then_has_block = False
    else_has_block = False
    in_else = False

    for child in alt_case_node.children:
        if child.type == "else_kw":
            in_else = True
            continue

        if child.type == "ifend_kw":
            continue

        if child.type != "condition_block":
            continue

        if in_else:
            else_has_block = True
        else:
            then_has_block = True

    if not then_has_block:
        then_kw = first_child(condition_node, "then_kw")
        warn_node(
            then_kw or condition_node,
            messages,
            "Empty IF THEN block",
        )

    if not else_has_block:
        warn_node(
            else_kw or alt_case_node,
            messages,
            "Empty IF ELSE block",
        )


def check_condition_alt(
    condition_node,
    condition_alt_node,
    messages: list[LintMessage],
) -> None:
    alt_case = first_child(
        condition_alt_node,
        "condition_alt_case",
    )

    if alt_case is not None:
        check_condition_alt_case(
            condition_node,
            alt_case,
            messages,
        )
        return

    then_block = first_child(
        condition_alt_node,
        "condition_block",
    )

    if then_block is None:
        then_kw = first_child(condition_node, "then_kw")

        warn_node(
            then_kw or condition_node,
            messages,
            "Empty IF THEN block",
        )


def check_condition_node(
    node,
    messages: list[LintMessage],
) -> None:
    if node.type != "condition":
        return

    condition_alt = first_child(
        node,
        "condition_alt",
    )

    # IF ... GOTO ...
    if condition_alt is None:
        return

    check_condition_alt(
        node,
        condition_alt,
        messages,
    )


def check_empty_conditions(
    node,
    source_bytes: bytes,
    messages: list[LintMessage],
) -> None:
    check_condition_node(
        node,
        messages,
    )

    for child in node.children:
        check_empty_conditions(
            child,
            source_bytes,
            messages,
        )


def check_old_keywords(
    node,
    source_bytes: bytes,
    messages: list[LintMessage],
) -> None:
    """
    Check for keywords that are potentially unsupported.

    Stuff like: DBEIN, which is only valid in older HiCAD

    """

    deprecated_keywords = ["DBEIN", "DBAUS"]

    if node.type == "guidance_noarg":
        text = node_text(node, source_bytes)
        if text in deprecated_keywords:
            line, col = point_to_line_col(node.start_point)
            messages.append(
                LintMessage(
                    line=line,
                    col=col,
                    severity="warning",
                    message=f"Keyword might not be supported in newer hicad: {text}",
                )
            )

        return

    for child in node.children:
        check_old_keywords(child, source_bytes, messages)


def check_bad_whitespace(source_bytes: bytes, messages: list[LintMessage]) -> None:
    """
    Check for tabs in the file, which should be spaces

    """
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


def check_point_split_function_call(
    node,
    source_bytes: bytes,
    messages: list[LintMessage],
) -> None:
    """
    Detect cases where a POINT argument looks like a split function call:

        POINT P A B/COS (X)

    The grammar may parse this as three arguments:

        arg1 = A
        arg2 = B/COS
        arg3 = (X)

    But semantically this is probably an invalid attempt at:

        B/COS(X)

    In POINT arguments, spaces separate arguments, so function calls should not
    contain whitespace between the function name and '('.
    """

    POINT_OPTION_NODES = {
        "point_2p_option",
        "point_opt_option",
        "point_a_option",
    }

    if node.type in POINT_OPTION_NODES:
        point_args = [
            child for child in node.children if child.type == "point_argument"
        ]

        for current_arg, next_arg in zip(point_args, point_args[1:]):
            current_text_raw = node_text(current_arg, source_bytes)
            current_text = current_text_raw.rstrip()

            next_text = node_text(next_arg, source_bytes).lstrip()

            match = POINT_SPLIT_FUNCTION_RE.search(current_text)

            if match is not None and next_text.startswith("("):
                function_name = match.group(2)

                line, col = point_to_line_col(current_arg.start_point)

                # current_text_raw normally has no leading whitespace because the
                # node starts at the argument itself, but keep this robust anyway.
                leading_len = len(current_text_raw) - len(
                    current_text_raw.lstrip(" \t")
                )
                function_col_offset = leading_len + match.start(2)

                messages.append(
                    LintMessage(
                        line=line,
                        col=col + function_col_offset,
                        severity="error",
                        message=(
                            "Whitespace between arithmetic function and '(' "
                            f"in POINT argument: {function_name} (...). "
                            f"Use {function_name}(...) instead."
                        ),
                    )
                )

    for child in node.children:
        check_point_split_function_call(child, source_bytes, messages)


def first_descendant_of_type(node, node_type: str):
    if node.type == node_type:
        return node

    for child in node.children:
        found = first_descendant_of_type(child, node_type)
        if found is not None:
            return found

    return None


def warn_sysvar(
    node,
    source_bytes: bytes,
    messages: list[LintMessage],
    action: str,
) -> None:
    text = node_text(node, source_bytes)
    line, col = point_to_line_col(node.start_point)

    messages.append(
        LintMessage(
            line=line,
            col=col,
            severity="warning",
            message=(
                f"{action} system variable {text}. "
                "System variables should usually not be modified directly."
            ),
        )
    )


def check_sysvar_assignment_node(
    node,
    source_bytes: bytes,
    messages: list[LintMessage],
) -> None:
    if node.type == "num_definition":
        target = next(
            (child for child in node.children if child.is_named),
            None,
        )

        if target is None:
            return

        sysvar = first_descendant_of_type(
            target,
            "num_special_sys_var",
        )

        if sysvar is not None:
            warn_sysvar(
                sysvar,
                source_bytes,
                messages,
                "Assignment to",
            )

        return

    if node.type == "assignment":
        if not any(child.type == "del_kw" for child in node.children):
            return

        sysvar = first_descendant_of_type(
            node,
            "num_special_sys_var",
        )

        if sysvar is not None:
            warn_sysvar(
                sysvar,
                source_bytes,
                messages,
                "Deletion of",
            )


def check_assignment_to_sysvar(
    node,
    source_bytes: bytes,
    messages: list[LintMessage],
) -> None:
    if node.has_error:
        return

    if node.is_missing:
        return

    check_sysvar_assignment_node(
        node,
        source_bytes,
        messages,
    )

    for child in node.children:
        check_assignment_to_sysvar(
            child,
            source_bytes,
            messages,
        )


def lint_source(
    source_bytes: bytes,
    lib_path: str,
    errors_only: bool = False,
) -> list[LintMessage]:
    parser = load_language_parser(lib_path)
    tree = parser.parse(source_bytes)
    root = tree.root_node

    tree = parser.parse(source_bytes)
    root = tree.root_node

    source_text = source_bytes.decode(HICAD_MAC_ENCODING, errors="replace")

    messages: list[LintMessage] = []

    collect_parse_errors(root, messages)
    check_condition_depth(root, messages, max_depth=6)
    check_bad_whitespace(source_bytes, messages)
    check_point_split_function_call(root, source_bytes, messages)

    if not errors_only:
        check_trailing_whitespace(source_text, messages)
        check_lowercase_keywords(root, source_bytes, messages)
        check_comment_rem_casing(root, source_bytes, messages)
        check_immediate_argument(root, source_bytes, messages)
        check_empty_loops(root, source_bytes, messages)
        check_empty_conditions(root, source_bytes, messages)
        check_old_keywords(root, source_bytes, messages)
        check_assignment_to_sysvar(root, source_bytes, messages)

    messages.sort(key=lambda m: (m.line, m.col, m.severity, m.message))
    return messages


def lint_file(
    path: str,
    lib_path: str,
    errors_only: bool = False,
) -> list[LintMessage]:
    with open(path, "rb") as f:
        source_bytes = f.read()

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

    return lint_source(source_bytes, lib_path, errors_only=errors_only)


def validate_encoding(source_bytes: bytes) -> None:
    """
    HiCAD files must be ANSI/Latin-1.

    Reject common Unicode BOMs before parsing.
    """

    if source_bytes.startswith(b"\xff\xfe"):
        raise ValueError("Unsupported encoding UTF-16 LE. Expected ANSI/Latin-1.")

    if source_bytes.startswith(b"\xfe\xff"):
        raise ValueError("Unsupported encoding UTF-16 BE. Expected ANSI/Latin-1.")

    if source_bytes.startswith(b"\xef\xbb\xbf"):
        raise ValueError("Unsupported encoding UTF-8 with BOM. Expected ANSI/Latin-1.")


def main() -> None:
    parser = argparse.ArgumentParser()

    version = importlib.metadata.version("hicad-lint")
    parser.add_argument("--version", action="version", version=version)

    parser.add_argument("file", help="The file to be parsed")
    parser.add_argument(
        "--ts-lib",
        default=DEFAULT_LANGUAGE_PATH,
        help="Path to the tree-sitter lib",
    )
    parser.add_argument(
        "--errors-only",
        action="store_true",
        help="Only run error checks and skip warning-only checks",
    )
    args = parser.parse_args()

    try:
        messages = lint_file(args.file, args.ts_lib, errors_only=args.errors_only)
    except Exception as exc:
        print(f"1:1: error: Linter crashed: {exc}")
        sys.exit(2)

    for msg in messages:
        print(str(msg))

    if any(msg.severity.lower() == "error" for msg in messages):
        sys.exit(1)

    sys.exit(0)


if __name__ == "__main__":
    main()
