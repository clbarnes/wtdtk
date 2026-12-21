# Agents

## Goals

- The `wtdtk_convert` package is intended to productize the scripts and notebooks found at <https://github.com/German-BioImaging/maddys-techdev-conversion>, so that researchers can convert and upload their data directly rather than needing to upload it to globus for a research software engineer to download, convert, and upload

## Validation

- Run `prek run --all-files` regularly to catch any linting issues

## Documentation style

- Every public module item function should have a docstring
- Docstrings should be in numpydoc format
- Docstrings are to be parsed by pdoc
- Do not duplicate e.g. type information from the function signature or name in the docstring, but do enumerate the arguments if explaining any of them
- Documentation should be as terse and human-skimmable as possible, rather than verbose AI-speak about "contracts" and "boundaries" and so on
- Check that any examples in docstrings are in sync with the code
