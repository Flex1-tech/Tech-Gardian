/**
 * Cloudflare Worker pour Tech-Gardian.
 *
 * Bot Telegram PUBLIC pour la veille sur la ROBOTIQUE APPLIQUÉE À LA SANTÉ.
 *
 * Fonctionnalités :
 * - Aucune liste blanche (tout utilisateur, groupe ou supergroupe autorisé).
 * - Réponses directes sans GitHub Actions pour : /start, /help, /themes, /planifier, /abonner, /desabonner.
 * - Seuls /veille et /podcast déclenchent GitHub Actions (repository_dispatch).
 * - Gestion des abonnements dans Cloudflare KV (binding SUBSCRIBERS).
 * - Détection du désabonnement automatique (événement Telegram my_chat_member quand le bot est bloqué/expulsé).
 * - Anti-abus : cooldown individuel (10 min pour veille, 30 min pour podcast) et file d'attente globale (clé running / waiting).
 * - Validation stricte des arguments (/veille [1-30], /podcast [3-20]).
 * - Sécurité webhook via header X-Telegram-Bot-Api-Secret-Token.
 */

// Source unique de synchronisation des commandes (identique à telegram_handler.COMMANDES)
const COMMANDES = {
  "/start": "Accueil et présentation de Tech-Gardian",
  "/help": "Afficher les commandes disponibles",
  "/themes": "Thème surveillé : robotique appliquée à la santé",
  "/veille": "Générer et envoyer le rapport de veille (PDF + Markdown)",
  "/podcast": "Générer le podcast (script + audio) et envoyer les fichiers",
  "/planifier": "Calendrier automatique : lundi et jeudi à 08h00 (Bénin)",
  "/abonner": "Recevoir automatiquement les rapports du lundi et jeudi",
  "/desabonner": "Se désabonner des envois automatiques",
};

// Association des commandes vers les types de dispatch GitHub Actions
const WORKFLOW_EVENTS = {
  veille: "generate_report",
  podcast: "generate_podcast",
};

const THEMES_TEXT =
  "🎯 <b>Thème surveillé : Robotique appliquée à la santé</b>\n\n" +
  "Innovations de la robotique dans le domaine médical :\n" +
  "• Chirurgie assistée par robot et micro-robotique chirurgicale\n" +
  "• Rééducation fonctionnelle et exosquelettes motorisés\n" +
  "• Prothèses bioniques intelligentes\n" +
  "• Robots de soins, d'assistance et logistique hospitalière\n\n" +
  "<b>Sources surveillées :</b> Nature Biomedical Engineering, IEEE Spectrum Robotics, MedTech Intelligence, " +
  "Medical Device Network, ScienceDaily, Techno-Science, The Robot Report...";

const PLANIFIER_TEXT =
  "📅 <b>Planification automatique :</b>\n\n" +
  "Rapport automatique sur la <b>robotique appliquée à la santé</b> chaque <b>lundi et jeudi à 08h00 (Bénin, 07:00 UTC)</b>.\n\n" +
  "Abonne-toi avec <code>/abonner</code> pour recevoir les synthèses dès leur parution.\n" +
  "Tu peux aussi lancer <code>/veille</code> ou <code>/podcast</code> à tout moment.";

function genererTexteAide() {
  let texte = "<b>Commandes disponibles sur Tech-Gardian :</b>\n\n";
  for (const [cmd, desc] of Object.entries(COMMANDES)) {
    texte += `<code>${cmd}</code> : ${desc}\n`;
  }
  texte += "\n<b>Arguments optionnels :</b>\n";
  texte += "• <code>/veille 10</code> (1 à 30 articles retenus, défaut 15)\n";
  texte += "• <code>/podcast 8</code> (3 à 20 minutes cibles, défaut 12)\n\n";
  texte += "<i>Confidentialité : Seul votre identifiant Telegram (chat_id) est conservé pour les abonnements.</i>";
  return texte;
}

// Envoie un message Telegram avec mode HTML
async function repondre(env, chatId, texte) {
  if (!env.TELEGRAM_BOT_TOKEN) return;
  try {
    await fetch(`https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/sendMessage`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        chat_id: chatId,
        text: texte,
        parse_mode: "HTML",
        disable_web_page_preview: true,
      }),
    });
  } catch (err) {
    console.error("Erreur sendMessage :", err);
  }
}

export default {
  async fetch(request, env) {
    // Health check
    if (request.method === "GET") {
      return Response.json({
        statut: "ok",
        service: "tech-gardian-bot",
        theme: "robotique_sante",
        commandes: Object.keys(COMMANDES),
      });
    }

    if (request.method !== "POST") {
      return new Response("Méthode non autorisée", { status: 405 });
    }

    // Vérification du secret webhook
    const secretEntrant = request.headers.get("X-Telegram-Bot-Api-Secret-Token");
    if (env.TELEGRAM_WEBHOOK_SECRET && secretEntrant !== env.TELEGRAM_WEBHOOK_SECRET) {
      return new Response("Accès non autorisé", { status: 401 });
    }

    // Toujours renvoyer 200 à Telegram pour éviter les renvois en boucle
    try {
      const update = await request.json();

      // 1. Gestion des événements de statut du bot dans un chat (my_chat_member)
      if (update.my_chat_member) {
        const mcm = update.my_chat_member;
        const newStatus = mcm.new_chat_member?.status;
        const chatId = mcm.chat?.id;
        if (chatId && (newStatus === "kicked" || newStatus === "left")) {
          if (env.SUBSCRIBERS) {
            await env.SUBSCRIBERS.delete(String(chatId));
            console.log(`Bot bloqué/retiré du chat ${chatId} : désabonnement automatique.`);
          }
        }
        return Response.json({ ok: true });
      }

      const msg = update.message;
      if (!msg || !msg.text) {
        return Response.json({ ok: true });
      }

      const chatId = msg.chat.id;
      const texteComplet = msg.text.trim();
      const tokens = texteComplet.split(/\s+/);
      const commandeBrute = tokens[0].split("@")[0].toLowerCase().replace(/^\//, "");
      const argumentStr = tokens[1];

      // Ignorer les messages simples qui ne sont pas des commandes
      if (!texteComplet.startsWith("/")) {
        return Response.json({ ok: true });
      }

      // 2. Traitement des commandes directes (sans GitHub Actions)
      if (commandeBrute === "start") {
        const welcome =
          "<b>Bienvenue sur Tech-Gardian</b> 🤖🏥\n\n" +
          "Veille technologique automatisée sur la <b>robotique appliquée à la santé</b>.\n\n" +
          genererTexteAide();
        await repondre(env, chatId, welcome);
        return Response.json({ ok: true });
      }

      if (commandeBrute === "help") {
        await repondre(env, chatId, genererTexteAide());
        return Response.json({ ok: true });
      }

      if (commandeBrute === "themes") {
        await repondre(env, chatId, THEMES_TEXT);
        return Response.json({ ok: true });
      }

      if (commandeBrute === "planifier") {
        await repondre(env, chatId, PLANIFIER_TEXT);
        return Response.json({ ok: true });
      }

      if (commandeBrute === "abonner") {
        if (env.SUBSCRIBERS) {
          await env.SUBSCRIBERS.put(
            String(chatId),
            JSON.stringify({
              subscribed_at: new Date().toISOString(),
              chat_type: msg.chat.type || "private",
            })
          );
        }
        await repondre(
          env,
          chatId,
          "✅ <b>Abonnement confirmé !</b>\n\nTu recevras automatiquement le rapport de veille et le podcast chaque <b>lundi et jeudi à 08h00 (Bénin)</b>."
        );
        return Response.json({ ok: true });
      }

      if (commandeBrute === "desabonner") {
        if (env.SUBSCRIBERS) {
          await env.SUBSCRIBERS.delete(String(chatId));
        }
        await repondre(
          env,
          chatId,
          "ℹ️ <b>Désabonnement pris en compte.</b>\nTu ne recevras plus les rapports automatiques. Tu peux te réabonner à tout moment avec <code>/abonner</code>."
        );
        return Response.json({ ok: true });
      }

      // Seules les commandes /veille et /podcast continuent
      const eventType = WORKFLOW_EVENTS[commandeBrute];
      if (!eventType) {
        await repondre(
          env,
          chatId,
          "❓ Commande non reconnue. Tape <code>/help</code> pour voir la liste des commandes."
        );
        return Response.json({ ok: true });
      }

      // 3. Validation des arguments
      let limite = 15;
      let duree = 12;

      if (commandeBrute === "veille" && argumentStr) {
        const val = parseInt(argumentStr, 10);
        if (!isNaN(val)) {
          limite = Math.max(1, Math.min(30, val));
        }
      }

      if (commandeBrute === "podcast" && argumentStr) {
        const val = parseInt(argumentStr, 10);
        if (!isNaN(val)) {
          duree = Math.max(3, Math.min(20, val));
        }
      }

      // 4. Système Anti-Abus (Cooldown individuel dans KV)
      if (env.SUBSCRIBERS) {
        const cleCooldown = `cd:${chatId}:${commandeBrute}`;
        const cooldownActif = await env.SUBSCRIBERS.get(cleCooldown);
        if (cooldownActif) {
          const expiration = parseInt(cooldownActif, 10);
          const secondesRestantes = Math.max(1, Math.round((expiration - Date.now()) / 1000));
          const minutes = Math.ceil(secondesRestantes / 60);
          await repondre(
            env,
            chatId,
            `⏳ <b>Commande en pause :</b> Merci de patienter encore ~${minutes} min avant de relancer <code>/${commandeBrute}</code>.`
          );
          return Response.json({ ok: true });
        }
      }

      // 5. Gestion de la file d'attente globale (Lock "running" & queue "waiting")
      if (env.SUBSCRIBERS) {
        const running = await env.SUBSCRIBERS.get("running");
        if (running) {
          // Un traitement est déjà en cours : on ajoute l'utilisateur dans la file d'attente
          let waitingList = [];
          const waitingRaw = await env.SUBSCRIBERS.get("waiting");
          if (waitingRaw) {
            try {
              waitingList = JSON.parse(waitingRaw);
            } catch (e) {
              waitingList = [];
            }
          }
          if (!waitingList.includes(String(chatId))) {
            waitingList.push(String(chatId));
            await env.SUBSCRIBERS.put("waiting", JSON.stringify(waitingList), { expirationTtl: 1800 });
          }

          await repondre(
            env,
            chatId,
            "⏳ <b>Un traitement est déjà en cours d'exécution.</b>\nTu as été ajouté à la liste d'attente et tu recevras le résultat dès qu'il sera disponible !"
          );
          return Response.json({ ok: true });
        }
      }

      // Enregistrer le cooldown (10 min pour veille, 30 min pour podcast)
      if (env.SUBSCRIBERS) {
        const ttlSec = commandeBrute === "veille" ? 600 : 1800;
        const cleCooldown = `cd:${chatId}:${commandeBrute}`;
        await env.SUBSCRIBERS.put(
          cleCooldown,
          String(Date.now() + ttlSec * 1000),
          { expirationTtl: ttlSec }
        );
        // Poser le verrou running (20 min max)
        await env.SUBSCRIBERS.put("running", String(Date.now()), { expirationTtl: 1200 });
      }

      // 6. Déclenchement de GitHub Actions via repository_dispatch
      if (!env.GITHUB_TOKEN || !env.GITHUB_REPOSITORY) {
        console.error("Configuration GitHub manquante (GITHUB_TOKEN ou GITHUB_REPOSITORY)");
        await repondre(
          env,
          chatId,
          "⚠️ Le service de veille est momentanément indisponible (configuration serveur). Réessaie plus tard."
        );
        return Response.json({ ok: true });
      }

      const payload = {
        chat_id: String(chatId),
        command: commandeBrute,
        limite: limite,
        duree: duree,
      };

      const ghResponse = await fetch(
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
            client_payload: payload,
          }),
        }
      );

      if (!ghResponse.ok) {
        const errTexte = await ghResponse.text();
        console.error("Erreur GitHub Actions dispatch :", ghResponse.status, errTexte);
        // Libérer le verrou running en cas d'erreur
        if (env.SUBSCRIBERS) {
          await env.SUBSCRIBERS.delete("running");
        }
        await repondre(
          env,
          chatId,
          "❌ Erreur lors du lancement du traitement sur les serveurs. Merci de réessayer dans un instant."
        );
        return Response.json({ ok: true });
      }

      await repondre(
        env,
        chatId,
        "⏳ Traitement en cours, tu recevras le résultat ici."
      );

      return Response.json({ ok: true });
    } catch (err) {
      console.error("Erreur générale Worker :", err);
      return Response.json({ ok: true });
    }
  },
};