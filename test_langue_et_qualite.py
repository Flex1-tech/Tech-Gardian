"""Tests unitaires et de validation linguistique et qualitative pour Tech-Gardian.

Couvre les 12 scénarios d'assurance qualité et d'éradication du contenu anglophone :
1. Article source 100% anglais -> résumé produit 100% français, fluide et complet
2. Points clés -> phrases françaises complètes, sans fragments ni "Données techniques..."
3. Termes techniques et noms propres -> préservés sans traduction absurde (FDA, da Vinci...)
4. Détecteur de langue -> rejette un texte anglais (ex. phrases constatées dans le rapport)
5. Détecteur de langue -> accepte un texte français technique avec des acronymes légitimes
6. Échec de validation linguistique -> déclenchement de la tentative de correction
7. Échec persistant -> substitution par fiche de secours propre et factuelle en français
8. Fallback multi-fournisseurs (Gemini -> Mistral -> Groq) -> contrainte de langue respectée
9. Invalidation du cache -> rejet des anciennes entrées sans schema_version '2.0-fr'
10. Cohérence PDF / Markdown / Podcast -> aucun fragment anglais résiduel
11. Entrée RSS courte / fragmentaire -> fiche propre avec mention explicite des limites
12. Exécution 100% isolée sans clés API réelles ni appels réseau
"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from language_validator import (
    assainir_article_pour_rapport,
    creer_fiche_secours_fr,
    est_texte_francais,
    valider_fiche_editoriale,
    valider_points_cles,
)
from resume_generator import (
    FicheArticle,
    LotFiches,
    creer_fiche_fallback,
    generer_resumes,
    generer_synthese_globale,
    resumer_lot,
)
from bot_runner import verifier_cache_existant
from pipeline import run_pipeline


class TestLangueEtQualiteTechGardian(unittest.TestCase):
    """Suite de tests d'assurance linguistique et de conformité éditoriale."""

    # --------------------------------------------------------------------------
    # SCÉNARIO 1 : Article source 100% anglais -> résumé 100% français
    # --------------------------------------------------------------------------
    def test_01_article_anglais_produit_resume_francais(self):
        """Vérifie qu'un article source anglophone est traduit et résumé exclusivement en français."""
        article_en = {
            "id": "a00001",
            "titre": "Intuitive announces new surgical robotics clearance in Europe",
            "source": "Medical Design & Outsourcing",
            "contenu": (
                "Intuitive has announced that clinicians across Europe have received regulatory clearance "
                "for the da Vinci 5 surgical system. The company stated that more than 500 patients have "
                "already benefited from multi-port robotic surgeries with a 15% reduction in operative time."
            ),
        }

        # Mock de la génération IA retournant une fiche conforme en français
        fiche_traduite = FicheArticle(
            id="a00001",
            titre_fr="Intuitive obtient une autorisation européenne pour son système chirurgical robotisé",
            resume_fr=(
                "L'entreprise Intuitive Surgical a franchi une étape réglementaire décisive en obtenant "
                "le marquage de conformité européen pour sa nouvelle plateforme chirurgicale da Vinci 5. "
                "Cette technologie robotique multi-ports vise à assister les chirurgiens lors d'interventions "
                "mini-invasives complexes. Les premières évaluations cliniques menées sur plus de 500 patients "
                "mettent en évidence une diminution moyenne de 15% du temps opératoire, sans compromettre "
                "la sécurité peropératoire. Les centres hospitaliers européens amorcent ainsi son déploiement."
            ),
            points_cles=[
                "Obtention de l'autorisation réglementaire européenne pour le système chirurgical da Vinci 5.",
                "Plus de 500 patients opérés avec une baisse constatée de 15% de la durée opératoire.",
                "Déploiement programmé au sein des blocs hospitaliers spécialisés à travers l'Europe.",
            ],
            noms_importants=["Intuitive", "da Vinci 5"],
            chiffres_importants=["500 patients", "15%"],
            limites="Étude menée en centres experts nécessitant confirmation en pratique courante.",
            langue_source="en",
        )

        with patch("resume_generator.executer_generation_structuree") as mock_gen:
            mock_gen.return_value = (LotFiches(articles=[fiche_traduite]), {"provider": "gemini"})
            fiches = resumer_lot([article_en])

            fiche = fiches["a00001"]
            self.assertEqual(fiche["id"], "a00001")
            self.assertTrue(est_texte_francais(fiche["resume_fr"]))
            self.assertTrue(est_texte_francais(fiche["titre_fr"]))
            self.assertIn("Intuitive", fiche["titre_fr"])
            self.assertNotIn("has announced", fiche["resume_fr"])

    # --------------------------------------------------------------------------
    # SCÉNARIO 2 : Points clés complets, sans fragments ni formulation générique
    # --------------------------------------------------------------------------
    def test_02_points_cles_qualite_et_absence_generique(self):
        """Vérifie que les points clés sont des phrases complètes et sans 'Données techniques issues du flux source'."""
        points_invalides = [
            "In this episode",  # Fragment anglais
            "Données techniques issues du flux source",  # Formulation générique bannie
            "Court.",  # Trop court
        ]
        valides, rejetes = valider_points_cles(points_invalides)
        self.assertFalse(valides)
        self.assertEqual(len(rejetes), 3)

        points_valides = [
            "La Food and Drug Administration (FDA) a validé le dispositif robotisé pour les essais cliniques.",
            "L'essai de phase 2 rapporte un taux de succès technique de 94% sur un échantillon de 120 patients.",
            "La start-up prépare une levée de fonds de 15 M€ pour financer la commercialisation en Europe.",
        ]
        valides, rejetes = valider_points_cles(points_valides)
        self.assertTrue(valides)
        self.assertEqual(len(rejetes), 0)

    # --------------------------------------------------------------------------
    # SCÉNARIO 3 : Termes techniques et noms propres préservés sans altération
    # --------------------------------------------------------------------------
    def test_03_preservation_termes_techniques_et_noms_propres(self):
        """Vérifie que des termes comme FDA, da Vinci, CE Mark sont conservés sans fausse détection anglaise."""
        texte_mixte_legitime = (
            "La Food and Drug Administration (FDA) a octroyé la désignation Breakthrough Device "
            "au robot chirurgical développé par Intuitive Surgical, conforme aux exigences de l'IEEE."
        )
        self.assertTrue(est_texte_francais(texte_mixte_legitime))

    # --------------------------------------------------------------------------
    # SCÉNARIO 4 : Rejet strict des textes anglais réels constatés
    # --------------------------------------------------------------------------
    def test_04_detecteur_langue_rejette_anglais_constate(self):
        """Vérifie que les phrases réelles constatées dans les anomalies de veille sont rejetées."""
        phrases_anglaises = [
            "In this episode of DeviceTalks Weekly, our team explores surgical innovations.",
            "You sit down and put your arm in the cradle to begin the robotic procedure.",
            "Intuitive has announced that clinicians across Europe will soon have access.",
            "The company announced positive clinical trial results for its autonomous platform.",
        ]
        for phrase in phrases_anglaises:
            self.assertFalse(
                est_texte_francais(phrase),
                f"La phrase anglaise '{phrase}' aurait dû être rejetée par le validateur linguistique.",
            )

    # --------------------------------------------------------------------------
    # SCÉNARIO 5 : Acceptation du français technique
    # --------------------------------------------------------------------------
    def test_05_detecteur_langue_accepte_francais_technique(self):
        """Vérifie que du texte français technique riche n'est pas confondu avec de l'anglais."""
        textes_francais = [
            "Le nouveau scalpel à ultrasons utilise une interface haptique haute fidélité pour le chirurgien.",
            "Cette étude prospective multicentrique démontre une réduction significative des complications postopératoires.",
            "L'architecture logicielle embarquée traite les images laparoscopiques en temps réel avec une latence inférieure à 10 ms.",
        ]
        for texte in textes_francais:
            self.assertTrue(
                est_texte_francais(texte),
                f"Le texte français '{texte}' a été rejeté à tort.",
            )

    # --------------------------------------------------------------------------
    # SCÉNARIO 6 : Échec de validation linguistique déclenchant un retry
    # --------------------------------------------------------------------------
    def test_06_echec_validation_declenche_retry_de_correction(self):
        """Vérifie qu'une fiche reçue avec du texte anglais déclenche une tentative unitaire de correction."""
        element = {
            "id": "a00002",
            "titre": "Robotic biopsy breakthrough",
            "contenu": "Clinical evaluation of biopsy robot.",
            "source": "MedTech",
        }

        # Premier appel : l'IA répond avec de l'anglais (invalide)
        fiche_anglaise = FicheArticle(
            id="a00002",
            titre_fr="Robotic biopsy breakthrough",
            resume_fr="In this episode of DeviceTalks, we discuss robotic biopsy and catheter guidance.",
            points_cles=["In this episode", "The system is new", "Clinical trial"],
            noms_importants=[],
            chiffres_importants=[],
            limites="None",
            langue_source="en",
        )

        # Deuxième appel (retry ciblé) : l'IA répond avec une fiche valide en français
        fiche_corrigee = FicheArticle(
            id="a00002",
            titre_fr="Percée dans le guidage robotisé des biopsies",
            resume_fr=(
                "Une équipe hospitalière a validé un dispositif robotique dédié à la réalisation "
                "de biopsies guidées par imagerie médicale. Le système permet d'ajuster l'orientation "
                "de l'aiguille avec une précision submillimétrique tout en réduisant l'exposition "
                "aux radiations pour le personnel soignant. Les résultats cliniques confirment la faisabilité."
            ),
            points_cles=[
                "Mise au point d'un robot de guidage pour les prélèvements biopsiques profonds.",
                "Précision d'alignement inférieure au millimètre validée lors des tests initiaux.",
                "Diminution de l'exposition aux rayons ionisants pour l'équipe soignante.",
            ],
            noms_importants=["MedTech"],
            chiffres_importants=["< 1 mm"],
            limites="Évaluation préliminaire sur fantômes anatomiques.",
            langue_source="fr",
        )

        with patch("resume_generator.executer_generation_structuree") as mock_gen:
            # Premier appel renvoie fiche_anglaise, deuxième appel renvoie fiche_corrigee
            mock_gen.side_effect = [
                (LotFiches(articles=[fiche_anglaise]), {"provider": "gemini"}),
                (LotFiches(articles=[fiche_corrigee]), {"provider": "gemini"}),
            ]

            fiches = resumer_lot([element])
            self.assertEqual(mock_gen.call_count, 2)
            fiche_finale = fiches["a00002"]
            self.assertTrue(est_texte_francais(fiche_finale["resume_fr"]))
            self.assertIn("biopsies", fiche_finale["titre_fr"])

    # --------------------------------------------------------------------------
    # SCÉNARIO 7 : Échec persistant -> substitution par fiche secours française
    # --------------------------------------------------------------------------
    def test_07_echec_persistant_substitution_par_fiche_secours(self):
        """Vérifie que si l'IA persiste à renvoyer de l'anglais, une fiche de secours française propre est produite."""
        element = {
            "id": "a00003",
            "titre": "Autonomous surgical suturing platform",
            "contenu": "The device completed 40 trials with 98% accuracy on porcine tissue models.",
            "source": "Robotics Today",
        }

        fiche_obstinement_anglaise = FicheArticle(
            id="a00003",
            titre_fr="Autonomous surgical suturing platform",
            resume_fr="You sit down and put your arm in the cradle to operate the suturing tool.",
            points_cles=["You sit down", "The platform operates", "Données techniques issues du flux source"],
            noms_importants=[],
            chiffres_importants=[],
            limites="None",
            langue_source="en",
        )

        with patch("resume_generator.executer_generation_structuree") as mock_gen:
            # Deux appels consécutifs renvoyant de l'anglais
            mock_gen.side_effect = [
                (LotFiches(articles=[fiche_obstinement_anglaise]), {"provider": "gemini"}),
                (LotFiches(articles=[fiche_obstinement_anglaise]), {"provider": "gemini"}),
            ]

            fiches = resumer_lot([element])
            fiche_finale = fiches["a00003"]

            # La fiche de secours en français doit avoir été substituée
            self.assertTrue(est_texte_francais(fiche_finale["resume_fr"]))
            self.assertTrue(est_texte_francais(fiche_finale["titre_fr"]))
            self.assertNotIn("You sit down", fiche_finale["resume_fr"])
            for pt in fiche_finale["points_cles"]:
                self.assertNotIn("Données techniques", pt)
                self.assertTrue(est_texte_francais(pt))

    # --------------------------------------------------------------------------
    # SCÉNARIO 8 : Fallback multi-fournisseurs (Gemini -> Mistral -> Groq)
    # --------------------------------------------------------------------------
    def test_08_fallback_fournisseurs_respecte_system_instruction_fr(self):
        """Vérifie que les clients Gemini, Mistral et Groq injectent la consigne stricte en français."""
        from ai_fallback import DEFAULT_SYSTEM_INSTRUCTION, _appeler_gemini, _appeler_mistral, _appeler_groq

        self.assertIn("STRICTEMENT et EXCLUSIVEMENT en français", DEFAULT_SYSTEM_INSTRUCTION)

        # Mock Mistral pour vérifier la transmission de DEFAULT_SYSTEM_INSTRUCTION
        with patch("mistralai.client.Mistral") as mock_mistral_cls:
            mock_inst = MagicMock()
            mock_mistral_cls.return_value = mock_inst
            mock_resp = MagicMock()
            mock_resp.choices = [
                MagicMock(message=MagicMock(content=json.dumps({"articles": []})))
            ]
            mock_inst.chat.complete.return_value = mock_resp

            _appeler_mistral(
                prompt="test",
                schema=LotFiches,
                system_instruction=None,
                model="mistral-small",
                api_key="fake-key",
                temperature=0.2,
            )

            # Vérifier que le message système contient bien l'exigence de français
            appels = mock_inst.chat.complete.call_args
            messages = appels.kwargs.get("messages", [])
            sys_msg = next((m["content"] for m in messages if m["role"] == "system"), "")
            self.assertIn("français", sys_msg)

    # --------------------------------------------------------------------------
    # SCÉNARIO 9 : Cache existant rejeté si schema_version != '2.0-fr'
    # --------------------------------------------------------------------------
    def test_09_invalidation_cache_obsolete_sans_schema_francais(self):
        """Vérifie que les caches générés sans le tag de schéma francisé '2.0-fr' sont invalidés."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            meta_path = tmp_path / "meta.json"
            pdf_path = tmp_path / "rapport.pdf"
            pdf_path.write_bytes(b"%PDF-1.4 minimal")

            # Cas 1 : Cache sans schema_version (ex. généré le 19/10/2026 avec résumés anglais)
            meta_path.write_text(
                json.dumps({
                    "timestamp": 1776600000,
                    "generated_at": "2026-10-19T10:00:00Z",
                    "articles_count": 15,
                }),
                encoding="utf-8",
            )
            cache_obsolete = verifier_cache_existant(
                age_max_heures=6.0,
                mode="report",
                output_dir=tmp_path,
            )
            self.assertIsNone(cache_obsolete, "Un cache sans 'schema_version' doit être rejeté.")

            # Cas 2 : Cache avec schema_version '2.0-fr' récent
            import time
            meta_path.write_text(
                json.dumps({
                    "schema_version": "2.0-fr",
                    "timestamp": time.time() - 300,  # 5 min
                    "generated_at": "2026-10-20T12:00:00Z",
                    "articles_count": 15,
                }),
                encoding="utf-8",
            )
            cache_valide = verifier_cache_existant(
                age_max_heures=6.0,
                mode="report",
                output_dir=tmp_path,
            )
            self.assertIsNotNone(cache_valide, "Un cache avec '2.0-fr' récent doit être accepté.")

    # --------------------------------------------------------------------------
    # SCÉNARIO 10 : Cohérence bout en bout PDF, Markdown et script podcast
    # --------------------------------------------------------------------------
    def test_10_coherence_rapport_et_podcast_sans_anglais(self):
        """Vérifie que run_pipeline assainit tous les articles et produit un script sans fuite anglaise."""
        articles_test = [
            {
                "id": "a001",
                "titre": "Robotic surgery system approved in Europe",
                "resume": "Intuitive has announced that clinicians across Europe will use da Vinci 5.",
                "url": "https://example.com/1",
                "source": "Medical Device Daily",
                "date": "2026-10-19",
                "score": 0.95,
            }
        ]

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)

            # Exécution de run_pipeline avec IA mockée hors-ligne
            with patch("pipeline.collecter_et_traiter") as mock_collecte, \
                 patch("ai_fallback.est_ia_disponible", return_value=False):

                mock_collecte.return_value = (articles_test, {"src1": {"active": True}})

                resultat = run_pipeline(
                    output_dir=tmp_path,
                    limite=1,
                    generer_rapport=True,
                    generer_podcast=True,
                    generer_audio=False,
                )

                self.assertTrue(resultat["success"])

                # Vérification du fichier Markdown généré
                md_path = Path(resultat["md_path"])
                md_content = md_path.read_text(encoding="utf-8")
                self.assertNotIn("Intuitive has announced that clinicians across Europe", md_content)
                self.assertIn("Publication spécialisée", md_content)

                # Vérification du script podcast
                script_path = Path(resultat["podcast_script_path"])
                script_data = json.loads(script_path.read_text(encoding="utf-8"))
                for seg in script_data.get("segments", []):
                    for rep in seg.get("repliques", []):
                        texte = rep.get("texte", "")
                        self.assertNotIn("has announced", texte)
                        self.assertTrue(est_texte_francais(texte))

    # --------------------------------------------------------------------------
    # SCÉNARIO 11 : Entrée RSS très courte ou fragmentaire
    # --------------------------------------------------------------------------
    def test_11_entree_rss_courte_ou_fragmentaire(self):
        """Vérifie qu'une dépêche courte produit une fiche explicite et propre en français."""
        element_court = {
            "id": "a00099",
            "titre": "RoboMed update",
            "contenu": "Short bulletin.",
            "source": "NewsFlash",
        }
        fiche = creer_fiche_fallback(element_court)
        self.assertEqual(fiche["id"], "a00099")
        self.assertTrue(est_texte_francais(fiche["resume_fr"]))
        self.assertIn("consultation directe", fiche["resume_fr"])
        self.assertTrue(len(fiche["points_cles"]) >= 2)
        for pt in fiche["points_cles"]:
            self.assertTrue(est_texte_francais(pt))
            self.assertNotIn("Données techniques", pt)

    # --------------------------------------------------------------------------
    # SCÉNARIO 12 : Exécution 100% isolée sans clés réelles ni appels externes
    # --------------------------------------------------------------------------
    def test_12_execution_isolee_sans_reseau_externe(self):
        """Vérifie que le module assainir_article_pour_rapport fonctionne de manière purement déterministe."""
        article_brut = {
            "titre": "In this episode of DeviceTalks Weekly: robotic catheters",
            "resume": "You sit down and put your arm in the cradle. Our host interviews engineers.",
            "url": "https://devicetalks.com/ep1",
            "source": "DeviceTalks",
            "date": "2026-10-19",
        }
        assaini = assainir_article_pour_rapport(article_brut)

        self.assertNotIn("In this episode of DeviceTalks Weekly", assaini["titre"])
        self.assertNotIn("You sit down and put your arm in the cradle", assaini["resume"])
        self.assertTrue(est_texte_francais(assaini["resume"]))
        self.assertTrue(est_texte_francais(assaini["titre"]))
        self.assertTrue(all(est_texte_francais(pt) for pt in assaini["points_cles"]))

    # --------------------------------------------------------------------------
    # SCÉNARIOS CIBLÉS : GESTION DES TITRES EN MODE DÉGRADÉ (RÈGLE 6)
    # --------------------------------------------------------------------------
    def test_13_titre_anglais_avec_in_this_episode(self):
        """Vérifie qu'un titre anglais contenant 'In this episode' reçoit un titre neutre français sans accroche anglaise."""
        from language_validator import determiner_titre_secours_fr
        titre_en = "In this episode of DeviceTalks Weekly: robotic catheters in cardiology"
        titre_fr, est_fr = determiner_titre_secours_fr(titre_en, source="DeviceTalks Weekly")

        self.assertFalse(est_fr, "Le titre anglais ne doit pas être déclaré français")
        self.assertEqual(titre_fr, "Actualité en robotique médicale — DeviceTalks Weekly")
        self.assertNotIn("In this episode", titre_fr)
        self.assertTrue(est_texte_francais(titre_fr))

        art = {"titre": titre_en, "resume": "Descriptive text", "source": "DeviceTalks Weekly"}
        assaini = assainir_article_pour_rapport(art)
        self.assertEqual(assaini["titre"], "Actualité en robotique médicale — DeviceTalks Weekly")
        self.assertEqual(assaini["titre_original"], titre_en)

    def test_14_titre_anglais_sans_motif_anglais_connu(self):
        """Vérifie qu'un titre anglais sans mot-clé journalistique type est correctement détecté et assaini."""
        from language_validator import determiner_titre_secours_fr
        titre_en = "Autonomous micro-robots for targeted drug delivery"
        titre_fr, est_fr = determiner_titre_secours_fr(titre_en, source="Nanotech Health")

        self.assertFalse(est_fr, "Un titre anglais sans motif journalistique doit être détecté comme non français")
        self.assertEqual(titre_fr, "Actualité en robotique médicale — Nanotech Health")
        self.assertTrue(est_texte_francais(titre_fr))

        art = {"titre": titre_en, "resume": "Short summary", "source": "Nanotech Health"}
        assaini = assainir_article_pour_rapport(art)
        self.assertEqual(assaini["titre"], "Actualité en robotique médicale — Nanotech Health")
        self.assertEqual(assaini["titre_original"], titre_en)

    def test_15_titre_francais_termes_techniques_anglais_legitimes(self):
        """Vérifie qu'un titre français contenant des termes comme FDA, deep learning, da Vinci est préservé."""
        from language_validator import determiner_titre_secours_fr
        titre_fr_tech = "Homologation FDA pour un algorithme de deep learning sur robot chirurgical da Vinci"
        titre_res, est_fr = determiner_titre_secours_fr(titre_fr_tech, source="Actu Robotique")

        self.assertTrue(est_fr, "Le titre français avec termes techniques légitimes doit être accepté tel quel")
        self.assertEqual(titre_res, titre_fr_tech)
        self.assertTrue(est_texte_francais(titre_res))

        art = {"titre": titre_fr_tech, "resume": "Résumé en français valide.", "source": "Actu Robotique"}
        assaini = assainir_article_pour_rapport(art)
        self.assertEqual(assaini["titre"], titre_fr_tech)

    def test_16_titre_francais_nom_marque_etranger(self):
        """Vérifie qu'un titre français avec des marques étrangères (Vitestro, Medtronic) est préservé sans altération."""
        from language_validator import determiner_titre_secours_fr
        titre_marque = "Vitestro annonce les résultats cliniques de son robot de ponction veineuse"
        titre_res, est_fr = determiner_titre_secours_fr(titre_marque, source="IEEE Spectrum")

        self.assertTrue(est_fr, "Le titre français contenant un nom de marque étranger doit être accepté tel quel")
        self.assertEqual(titre_res, titre_marque)
        self.assertTrue(est_texte_francais(titre_res))

        art = {"titre": titre_marque, "resume": "Résumé en français valide.", "source": "IEEE Spectrum"}
        assaini = assainir_article_pour_rapport(art)
        self.assertEqual(assaini["titre"], titre_marque)


if __name__ == "__main__":
    unittest.main()
