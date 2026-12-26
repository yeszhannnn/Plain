"""Console fixture classification shared by the release example runners."""

import glob
import os

# These are dedicated scenario/diagnostic expectations, not program stdout.
NON_STDOUT_GOLDENS = {"workspaces/cache", "workspaces/dispatch", "type-errors/two"}
SHARED_GOLDENS = {"python_worker/results": ("python_worker/scalar", "python_worker/batch")}


def example_goldens(root):
    paths = sorted(glob.glob(os.path.join(root, "*.expected")) + glob.glob(os.path.join(root, "*", "*.expected")))
    cases = {}
    for golden in paths:
        name = os.path.relpath(golden[:-len(".expected")], root).replace(os.sep, "/")
        if name in NON_STDOUT_GOLDENS:
            continue
        for source in SHARED_GOLDENS.get(name, (name,)):
            if not os.path.isfile(os.path.join(root, *source.split("/")) + ".eng"):
                raise ValueError(f"{name}.expected: missing source {source}.eng")
            if source in cases:
                raise ValueError(f"multiple golden files for {source}.eng")
            cases[source] = golden
    return cases
