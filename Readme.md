# Linter for HiCAD Macro files

This is a linter which uses [tree-sitter-hicad](https://github.com/petrisch/tree-sitter-hicad)
as its parser. Then adds linting functionality on top of it.
It detects:

- Trailing whitespace
- Too much nested if statements (hardcoded over 6)
- Keywords in lowercase (Thou they should work is not recomended.)

There is different ways to set things up.
There is no plan on releasing it on pypi.org,
so just grab the git repo and do a:

```bash
uv tool install .
```

Now `hicad-lint` should be in path and can be tested with:

```bash
hicad-lint --ts-lib "path/to/tree-sitter-hicad/build/hicad.so or dll" yours.MAC
```

The lib path can also be set in env and is the output from tree-sitter-hicad.
`set HICAD_TS_LIB=C:\path\to\hicad.dll`

Once this gives output similar to this:

```
16:13: error: Conditions nested deeper than 6 levels: depth=7
```

Now it can be setup in neovim using [mfussenegger/nvim-lint](https://github.com/mfussenegger/nvim-lint):

```lua
  {
    "mfussenegger/nvim-lint",
    event = { "BufReadPre", "BufNewFile" },
    config = function()
      local lint = require("lint")

      lint.linters.hicad_lint = {
        name = "hicad-lint",
        cmd = "hicad-lint",

        args = {
          -- "C:/Users/patrick.joerg/repo/hicad-macro-lint/hicad_lint.py",
          "--ts-lib",
          "path/to/tree-sitter-hicad/build/hicad.so or dll",
        },

        stdin = false,
        append_fname = true,
        ignore_exitcode = true,

        parser = require("lint.parser").from_pattern(
          [[(%d+):(%d+): (%w+): (.+)]],
          { "lnum", "col", "severity", "message" },
          {
            error = vim.diagnostic.severity.ERROR,
            warning = vim.diagnostic.severity.WARN,
          }
        ),
      }
```

## TODO

- [x] Make comments case warning
- [x] Make the linter to highlight `POINT A0 X Y` to seperate the 0
- [x] Make a warning for empty loops or conditions
- [x] Give warning for DBEIN/DBAUS for it beeing old
- [x] Warn for every tab that should be a space
