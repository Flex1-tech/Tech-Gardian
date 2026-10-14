/**
 * Cloudflare Worker pour Tech-Gardian.
 *
 * Reçoit les messages Telegram (webhook), déclenche le workflow
 * GitHub Actions correspondant (repository_dispatch) et répond vite.
 *
 * Secrets / variables Cloudflare à créer
 * (Workers & Pages > ton Worker > Settings > Variables and Secrets) :
 *   - TELEGRAM_BOT_TOKEN      (Secret)   token donné par BotFather
 *   - GITHUB_TOKEN            (Secret)   PAT fine-grained, Contents: Read and write
 *   - GITHUB_REPOSITORY       (Variable) ex. "ton-user/ton-repo"
 *   - TELEGRAM_WEBHOOK_SECRET (Secret)   chaîne aléatoire (A-Z, a-z, 0-9, _ et -)
 *
 * Ne JAMAIS écrire de vrais secrets dans ce fichier.
 *
 * Corps attendu depuis Telegram :
 * { "message": { "chat": { "id": 123456 }, "text": "/veille" } }
 */

// Commande Telegram -> event_type du repository_dispatch
// (à déclarer dans le workflow : on.repository_dispatch.types)
const COMMANDS = {
  veille: "generate_report",
  podcast: "generate_podcast",
  themes: "generate_report",
  planifier: "schedule_setup",
};

const HELP_TEXT =
  "Bienvenue sur Tech-Gardian !\n\n" +
  "Commandes disponibles :\n" +
  "/veille - générer le rapport de veille\n" +
  "/podcast - générer le podcast\n" +
  "/themes - lister les thèmes\n" +
  "/planifier - configurer la planification";

// Envoie un message Telegram à un utilisateur
async function reply(env, chatId, text) {
  try {
    await fetch(
      `https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/sendMessage`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ chat_id: chatId, text }),
      }
    );
  } catch (err) {
    console.error("Erreur sendMessage:", err);
  }
}

export default {
  async fetch(request, env) {
    // Santé du service
    if (request.method === "GET") {
      return Response.json({
        status: "ok",
        service: "tech-gardian-worker",
        endpoints: ["/veille", "/podcast", "/themes", "/planifier"],
      });
    }

    if (request.method !== "POST") {
      return new Response("Method not allowed", { status: 405 });
    }

    // Vérifie que l'appel vient bien de Telegram
    if (
      request.headers.get("X-Telegram-Bot-Api-Secret-Token") !==
      env.TELEGRAM_WEBHOOK_SECRET
    ) {
      return new Response("Unauthorized", { status: 401 });
    }

    // Vérifie la configuration
    if (!env.GITHUB_TOKEN || !env.GITHUB_REPOSITORY || !env.TELEGRAM_BOT_TOKEN) {
      console.error(
        "Configuration incomplète : GITHUB_TOKEN, GITHUB_REPOSITORY, TELEGRAM_BOT_TOKEN requis"
      );
      return Response.json({ ok: true });
    }

    // NB : on renvoie toujours 200 à Telegram, sinon il réessaie
    // le webhook en boucle et déclencherait plusieurs workflows.
    try {
      const body = await request.json();
      const msg = body.message;

      if (!msg || !msg.text) {
        return Response.json({ ok: true });
      }

      const chatId = msg.chat.id;
      // "/veille@TechGardianBot arg" -> "veille"
      const command = msg.text.trim().split(/[\s@]/)[0].replace(/^\//, "");

      if (command === "start" || command === "help") {
        await reply(env, chatId, HELP_TEXT);
        return Response.json({ ok: true });
      }

      const eventType = COMMANDS[command];
      if (!eventType) {
        await reply(env, chatId, "Commande inconnue. Tape /start pour l'aide.");
        return Response.json({ ok: true });
      }

      // Paramètres transmis au workflow (github.event.client_payload)
      const params = {
        chat_id: chatId,
        command,
        ...(command === "themes" && { action: "list_themes" }),
        ...(command === "planifier" && { action: "configure", hours: 24 }),
      };

      const res = await fetch(
        `https://api.github.com/repos/${env.GITHUB_REPOSITORY}/dispatches`,
        {
          method: "POST",
          headers: {
            Authorization: `Bearer ${env.GITHUB_TOKEN}`,
            Accept: "application/vnd.github+json",
            "User-Agent": "tech-gardian-worker",
            "Content-Type": "application/json",
          },
          body: JSON.stringify({
            event_type: eventType,
            client_payload: params,
          }),
        }
      );

      if (!res.ok) {
        console.error("Erreur GitHub Actions:", res.status, await res.text());
        await reply(
          env,
          chatId,
          "Erreur au lancement du traitement, réessaie plus tard."
        );
        return Response.json({ ok: true });
      }

      await reply(
        env,
        chatId,
        "⏳ Traitement en cours, tu recevras le résultat ici."
      );
      return Response.json({ ok: true });
    } catch (err) {
      console.error("Erreur interne du worker:", err);
      return Response.json({ ok: true });
    }
  },
};