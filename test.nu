let dll = "C:/Users/patrick.joerg/repo/tree-sitter-hicad/build/hicad.dll"

uv tool install .

ls "test" | each { |row|
  # print $row.name
  lint $row.name}


def lint [test] {
    print $"Test ($test):"
    print "_______"

    let result = (hicad-lint --ts-lib $dll $test | complete)

    if ($result.stdout | str length) > 0 {
        print $result.stdout
    }

    if ($result.stderr | str length) > 0 {
        print $result.stderr
        print $"Test ($test): (ansi red)FAILED"
    }
}
