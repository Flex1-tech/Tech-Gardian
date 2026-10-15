# Tech-Gardian 🤖🏥

Système de veille technologique automatisé sur la **robotique appliquée à la santé** :
collecte RSS multi-sources, scoring thématique et pertinence clinique, résumés structurés Gemini, rapports PDF/Markdown, et podcast à deux voix (Camille & Idriss) synthétisé avec le modèle open-weight **Kokoro-82M**.

Le bot Telegram est public et accessible sans liste blanche.

---

## 🏛️ Architecture globale

```text
[ Utilisateur Telegram ]
         │
         │ Commande (/veille, /podcast, /abonner, etc.)
         ▼
[ Cloudflare Worker (worker.js) ]
  ├── Réponses directes : /start, /help, /themes, /planifier, /abonner, /desabonner
  ├── KV "SUBSCRIBERS"  : Abonnements, Anti-abus (cooldown) & File d'attente (running/waiting)
  └── Si /veille ou /podcast : Déclenchement repository_dispatch
         │
         ▼
[ GitHub Actions (.github/workflows/tech-gardian.yml) ]
  ├── Déclencheurs : Cron (lundi & jeudi 08h00 Bénin / 07:00 UTC), dispatch, manuel
  ├── Exécution sécurisée de bot_runner.py
  ├── Pipeline de veille : Collecte RSS -> Scoring -> Gemini -> PDF/MD
  ├── Podcast : Contexte éditorial -> Script dialogué -> Synthèse audio Kokoro-82M
  ├── Notifications en direct Telegram (progression dynamique)
  └── Diffusion multi-destinataires (demandeur + file d'attente + abonnés KV)
         │
         ▼
[ Utilisateur Telegram & Abonnés ]
  └── Fichiers reçus : rapport.pdf, rapport.md, podcast_script.json, podcast.mp3 (audio)
```

---

## ⚙️ Secrets et Variables

### Secrets GitHub Actions (`Settings > Secrets and variables > Actions > Secrets`)
- `GEMINI_API_KEY` : Clé d'API Google Gemini (résumés enrichis et script éditorial).
- `MISTRAL_API_KEY` : Clé d'API Mistral AI (fallback niveau 2 pour les résumés et scripts).
- `GROQ_API_KEY` : Clé d'API Groq (fallback niveau 3 ultra-rapide).
- `GROK_API_KEY` : Alias de compatibilité pour `GROQ_API_KEY`.
- `TELEGRAM_BOT_TOKEN` : Token fourni par `@BotFather`.
- `TELEGRAM_CHAT_ID` : Chat ID de l'administrateur / destinataire par défaut.
- `CF_ACCOUNT_ID` : ID de compte Cloudflare.
- `CF_KV_NAMESPACE_ID` : ID du namespace Cloudflare KV `SUBSCRIBERS`.
- `CF_API_TOKEN` : Token API Cloudflare avec permissions d'écriture/lecture sur le KV.
- `GITHUB_TOKEN` : Token d'accès GitHub (automatique ou PAT) pour le chaînage et dépilement des requêtes Telegram en attente.

### Variables GitHub Actions (`Settings > Secrets and variables > Actions > Variables`)
- `ENABLE_AUDIO` : `1` ou `true` pour activer la synthèse vocale Kokoro-82M.

### Variables Cloudflare Worker (`Settings > Variables and Secrets`)
- `TELEGRAM_BOT_TOKEN` (Secret)
- `GITHUB_TOKEN` (Secret - Fine-grained PAT avec accès `Contents: Read and write`)
- `GITHUB_REPOSITORY` (Variable, ex. `Flex1-tech/Tech-Gardian`)
- `TELEGRAM_WEBHOOK_SECRET` (Secret)
- Binding KV : `SUBSCRIBERS` relié au namespace KV créé.

---

## 📦 Cloudflare KV et Déploiement Worker

### 1. Création du Namespace KV
Dans le dashboard Cloudflare :
`Workers & Pages > KV > Create Namespace` -> Nom : `tech-gardian-subscribers`.
Liez ce namespace dans les paramètres de votre Worker avec le binding `SUBSCRIBERS`.

### 2. Déploiement du Worker
Le fichier `worker.js` peut être déployé via Wrangler ou copié dans l'interface Cloudflare Workers.

### 3. Configuration du Webhook Telegram
```bash
curl -F "url=https://<ton-worker>.<ton-subdomain>.workers.dev" \
     -F "secret_token=<TON_TELEGRAM_WEBHOOK_SECRET>" \
     https://api.telegram.org/bot<TON_TELEGRAM_BOT_TOKEN>/setWebhook
```

---

## 🔒 Confidentialité & Données personnelles

Aucune donnée personnelle ou profil utilisateur n'est collecté ni stocké.
Seul l'identifiant technique `chat_id` est enregistré dans le namespace KV lors d'une commande `/abonner` afin de permettre la distribution automatique des rapports du lundi et du jeudi. L'utilisateur peut se désabonner immédiatement via `/desabonner` ou en bloquant le bot (détecté automatiquement).

---

## 🎧 Synthèse Audio : Modèle Kokoro-82M

Le podcast à deux voix est vocalisé grâce au modèle open-weight **Kokoro-82M** (`hexgrad/Kokoro-82M`) :
- **Camille** (`animateur_a`) : voix féminine (`ff_siwis`).
- **Idriss** (`animateur_b`) : voix masculine (`am_adam` ou modulation).
Les fichiers de poids ONNX (`kokoro-v1.0.onnx` et `voices-v1.0.bin`) sont téléchargés et mis en cache automatiquement lors de la première génération audio.

---

## 🧪 Commandes de test en local

```bash
# 1. Installation de l'environnement virtuel
python -m venv .venv
.venv\Scripts\activate   # Windows (.venv/bin/activate sous Linux)
pip install -r requirements-dev.txt

# 2. Exécution des tests unitaires déterministes (sans réseau ni clé API)
python -m unittest test_reports test_podcast test_consistency

# 3. Test du Bot Runner en local (mode rapport avec 5 articles)
python bot_runner.py --mode report --limite 5

# 4. Test d'affichage du thème
python bot_runner.py --mode themes
```
