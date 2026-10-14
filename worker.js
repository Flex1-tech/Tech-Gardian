/** Cloudflare Worker pour Tech-Gardian.

Réçoit les requêtes Telegram, valide l'appel, déclenche le workflow
GitHub Actions et renvoie une réponse rapide.

DO NOT place real secrets in this file - use Cloudflare Secrets.
Utilise les secrets Cloudflare : TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID,
GITHUB_REPOSITORY, GITHUB_TOKEN, RUN_SCRIPT_PARAMS.

POST body attendu depuis Telegram :
{
  "message": { "chat": { "id": 123456, "title": "..." }, "text": "/veille" }
} */
import { handleRequest } from "@cloudflare/ogles";

const env = {
  GITHUB_REPOSITORY: process.env.GITHUB_REPOSITORY,
  GITHUB_TOKEN: process.env.GITHUB_TOKEN,
  TELEGRAM_BOT_TOKEN: process.env.TELEGRAM_BOT_TOKEN,
  TELEGRAM_CHAT_ID: process.env.TELEGRAM_CHAT_ID,
};

// Mapping des commandes vers les scripts GitHub Actions
const COMMAND_SCRIPT_MAP = {
 veille: "generate_report.py",
  podcast: "generate_podcast.py",
  planifier: "schedule_setup.py",
};

export async function post(request) {
  try {
    const body = await request.json();

    // Extraire le message Telegram
    const telegramMessage = body.message;
    if (!telegramMessage || !telegramMessage.text) {
      return new Response(
        JSON.stringify({ error: "Aucun message Telegram trouvé" }),
        { headers: { "Content-Type": "application/json" }, status: 400 }
      );
    }

    const chatId = telegramMessage.chat.id;
    const text = telegramMessage.text.trim();

    // Commandes supportées
    if (!COMMAND_SCRIPT_MAP[text]) {
      return new Response(
        JSON.stringify({ error: "Commande inconnue", help: "/start" }),
        { headers: { "Content-Type": "application/json" }, status: 404 }
      );
    }

    script = COMMAND_SCRIPT_MAP[text];

    // Construire les paramètres pour le workflow GitHub Actions
    const params = {
      chat_id: chatId,
      ...(text === "themes" && { action: "list_themes" }),
      ...(text === "planifier" && { action: "configure", hours: 24 }),
    };

    // Déclener le workflow GitHub Actions
    if (!env.GITHUB_TOKEN || !env.GITHUB_REPOSITORY) {
      return new Response(
        JSON.stringify({
          error: "Configuration Cloudflare incomplete",
          needed: "GITHUB_TOKEN + GITHUB_REPOSITORY",
        }),
        { headers: { "Content-Type": "application/json" }, status: 500 }
      );
    }

    const workflowDispatchResponse = await fetch(
      `https://api.github.com/repos/${env.GITHUB_REPOSITORY}/dispatches`,
      {
        method: "POST",
        headers: {
          "Authorization": f"token ${env.GITHUB_TOKEN}",
          "Accept": "application/vnd.github+json",
        },
        body: JSON.stringify({
          event_type: script,
          client_payload: params,
        }),
      }
    );

    if (!workflowDispatchResponse.ok) {
      const errText = await workflowDispatchResponse.text();
      return new Response(
        JSON.stringify({ error: "Erreur GitHub Actions", details: errText }),
        { headers: { "Content-Type": "application/json" }, status: 502 }
      );
    }

    // Réponse rapide : le workflow tourne en arrière-plan
    return new Response(
      JSON.stringify({
        status: "déclenché",
        event: script,
        chat_id: chatId,
        message: "Traitement en cours en arrière-plan",
      }),
      { headers: { "Content-Type": "application/json" }, status: 202 }
    );

  } catch (err) {
    logger.error("Worker error:", err);
    return new Response(
      JSON.stringify({ error: "Erreur interne du worker", details: err.message }),
      { headers: { "Content-Type": "application/json" }, status: 500 }
    );
  }
}

/** GET pour la santé du service. */
export async function get(request) {
  return new Response(
    JSON.stringify({
      status: "ok",
      service: "tech-gardian-worker",
      endpoints: ["/veille", "/podcast", "/themes", "/planifier"],
    }),
    { headers: { "Content-Type": "application/json" } }
  );
}