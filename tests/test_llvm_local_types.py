"""Regression for repeated whole-program local-type resolution during LLVM lowering."""
import io
import unittest
from unittest.mock import patch

import engc


class LocalTypeLowering(unittest.TestCase):
    def test_resolves_each_checked_local_at_most_once_per_emitter(self):
        names = ("apple", "brook", "cedar", "delta", "ember")
        source = "".join(
            f"to find the {name} score of a number\n"
            "  set temporary to the number times 2.\n"
            "  give back temporary.\n"
            "that's all.\n"
            f"say the {name} score of {i}.\n"
            for i, name in enumerate(names, 1)
        )
        source += (
            "set build to a function that turns x into a function that turns y into x plus y.\n"
            "set inc to build applied to 5.\n"
            "say inc applied to 7.\n"
        )
        program = engc.compile_source(source)
        types_class = type(program.types)
        original = types_class.variables
        before = original(program.types, "local")
        self.assertGreaterEqual(len({owner for _, owner, _ in before}), len(names) + 2)

        resolved_rows = 0

        def counted(types, scope):
            nonlocal resolved_rows
            rows = original(types, scope)
            if types is program.types and scope == "local":
                resolved_rows += len(rows)
            return rows

        with patch.object(types_class, "variables", counted):
            ir = engc.emit_llvm(program)

        # Avoid a wall-clock threshold or an absolute call count. A single
        # emitter need not repeatedly deep-resolve unrelated function locals.
        self.assertLessEqual(resolved_rows, len(before))
        self.assertEqual(repr(original(program.types, "local")), repr(before))
        self.assertEqual(engc.emit_llvm(program), ir)
        for name in names:
            self.assertIn(f"@plain.{name}_score", ir)
        out = io.StringIO()
        engc.run(program, out=out)
        self.assertEqual(out.getvalue(), "2\n4\n6\n8\n10\n12\n")
