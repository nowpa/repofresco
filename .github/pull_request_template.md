## What changed

## Why

## Tests
- [ ] Test suite passes (`python3 -m unittest discover -s tests`)
- [ ] New/changed behaviour is locked by a test, with a nearby honest
      case that must keep working (see CONTRIBUTING.md)
- [ ] README/CHANGELOG (`## Unreleased`) updated if claims changed;
      test count updated if it changed
- [ ] `examples/demo.svg` regenerated if demo output changed
      (`python3 repofresco.py --demo -o examples/demo.svg`)
- [ ] No claim without a test or a runnable example
