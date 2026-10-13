# Tech-Gardian

Outil de veille technologique : il normalise des articles RSS, génère des
résumés structurés avec Gemini, puis produit des rapports PDF ou Markdown.

## Modules principaux

- `article_contract.py` : contrat commun des articles (`date`, `source`,
  `titre`, `resume`, `score`, `url`).
- `resume_generator.py` : résumés article par article (`generer_resumes`) et
  synthèse globale optionnelle (`generer_synthese_globale`).
- `pdf_generator.py` : rapports PDF (`generer_pdf`) et Markdown
  (`generer_markdown`).
- `rss_diagnostic.py` : outil manuel d'analyse des schémas de flux RSS.

## Installation

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

Créez un fichier `.env` local contenant `GEMINI_API_KEY=...`. Ce fichier n'est
jamais versionné.

## Vérification

```bash
python -m unittest -v test_reports.py
```

Les rapports et exports RSS sont régénérables et placés hors du suivi Git.
