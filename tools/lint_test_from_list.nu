# Nushell script: From a file containing a list of files,
# lint them and print if they contain errors

export def test_lint [
  --path(-p): string
  --tsLib(-l): string
] {
  open $path
  | lines
  | each {|f|

    let result = (
        hicad-lint --ts-lib $tsLib --errors-only $f
     | complete
    )
      if ($result.stdout | str contains "error") {
        print $"($f)"
      }
    }
}
