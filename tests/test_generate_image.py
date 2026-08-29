from __future__ import annotations

import importlib.util
from pathlib import Path
import unittest


MODULE_PATH = Path(__file__).parents[1] / "scripts" / "generate_image.py"
SPEC = importlib.util.spec_from_file_location("generate_image", MODULE_PATH)
assert SPEC and SPEC.loader
generate_image = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(generate_image)


class EndpointTests(unittest.TestCase):
    def test_codex_endpoint_accepts_v1_base(self) -> None:
        self.assertEqual(
            generate_image.build_endpoint("https://gateway.example/v1/"),
            "https://gateway.example/v1/images/generations",
        )

    def test_atlas_submit_endpoint(self) -> None:
        self.assertEqual(
            generate_image.build_atlas_endpoints("https://api.atlascloud.ai/api/v1/"),
            "https://api.atlascloud.ai/api/v1/model/generateImage",
        )

    def test_atlas_prediction_endpoint(self) -> None:
        self.assertEqual(
            generate_image.build_atlas_endpoints(
                "https://api.atlascloud.ai/api/v1", "prediction-123"
            ),
            "https://api.atlascloud.ai/api/v1/model/prediction/prediction-123",
        )


class AtlasResponseTests(unittest.TestCase):
    def test_unwraps_data(self) -> None:
        self.assertEqual(
            generate_image.atlas_response_data({"code": 200, "data": {"id": "p1"}}),
            {"id": "p1"},
        )

    def test_accepts_unwrapped_response(self) -> None:
        self.assertEqual(
            generate_image.atlas_response_data({"id": "p1", "status": "processing"}),
            {"id": "p1", "status": "processing"},
        )


if __name__ == "__main__":
    unittest.main()
