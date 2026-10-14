from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from google.genai.errors import ServerError

import api
import resume_generator


class ApiPdfTests(unittest.TestCase):
    def test_pdf_route_generates_and_returns_pdf(self):
        with TemporaryDirectory() as repertoire:
            with (
                patch.dict(api._cache, {"articles": [{
                    "titre": "Article de test",
                    "url": "https://example.org/article",
                    "source": "Source de test",
                    "resume": "Résumé de test",
                    "score": 80,
                }]}),
                patch.object(api, "DOSSIER", Path(repertoire)),
            ):
                response = TestClient(api.app).get("/api/pdf")
            pdf_path = Path(repertoire) / "veille.pdf"
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["content-type"], "application/pdf")
            self.assertTrue(pdf_path.is_file())
            self.assertTrue(response.content.startswith(b"%PDF"))


class ResumeFallbackTests(unittest.TestCase):
    def setUp(self):
        model_cache_precedent = dict(resume_generator._model_cache)
        self.addCleanup(resume_generator._model_cache.update, model_cache_precedent)
        resume_generator._model_cache.update(expires_at=0.0, names=())

    def test_uses_available_fallback_when_configured_model_is_unavailable(self):
        expected = resume_generator.LotFiches(articles=[
            resume_generator.FicheArticle(
                id="a00001",
                resume_fr="Résumé de test.",
                points_cles=[],
                noms_importants=[],
                chiffres_importants=[],
                limites="",
                langue_source="fr",
            )
        ])
        models = SimpleNamespace(
            list=lambda: [
                SimpleNamespace(
                    name="models/gemini-primary-flash",
                    supported_actions=["generateContent"],
                ),
                SimpleNamespace(
                    name="models/gemini-fallback-flash",
                    supported_actions=["generateContent"],
                ),
                SimpleNamespace(
                    name="models/gemini-tts",
                    supported_actions=["generateContent"],
                ),
            ],
            generate_content=unittest.mock.Mock(
                side_effect=[
                    ServerError(503, {"error": {"message": "busy"}}),
                    SimpleNamespace(parsed=expected),
                ]
            ),
        )
        client = SimpleNamespace(models=models)

        with (
            patch.object(resume_generator, "MODEL", "gemini-primary-flash"),
            patch.object(
                resume_generator,
                "MODEL_FALLBACKS",
                ("gemini-fallback-flash",),
            ),
            patch.object(resume_generator, "get_client", return_value=client),
        ):
            fiches = resume_generator.resumer_lot([{"id": "a00001"}])

        self.assertEqual(fiches["a00001"]["resume_fr"], "Résumé de test.")
        self.assertEqual(
            [call.kwargs["model"] for call in models.generate_content.call_args_list],
            ["gemini-primary-flash", "gemini-fallback-flash"],
        )


if __name__ == "__main__":
    unittest.main()
