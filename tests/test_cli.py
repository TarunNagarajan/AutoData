from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))

from autodata.cli import main


class CliTests(unittest.TestCase):
    def test_benchmark_command_creates_artifact(self):
        with tempfile.TemporaryDirectory(prefix="autodata-cli-") as temp:
            output = Path(temp) / "bench"
            self.assertEqual(main(["benchmark", "--output-dir", str(output)]), 0)
            artifact = output / "benchmark.json"
            self.assertTrue(artifact.exists())
            data = json.loads(artifact.read_text(encoding="utf-8"))
            self.assertEqual(data["benchmark"], "deterministic-replay-v2")
            self.assertEqual(data["summary"]["mode"], "deterministic")
            self.assertTrue((output / "benchmark.integrity.json").exists())


if __name__ == "__main__":
    unittest.main()
