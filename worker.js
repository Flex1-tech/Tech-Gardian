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
 * - File d'attente robuste : chaque demande est enregistrée sous une clé individuelle
 *   `queue:<uuid>` contenant {id, chat_id, commande, limite, duree, ts, tentatives}.
 * - Anti-abus : cooldown individuel (10 min pour veille, 30 min pour podcast).
 * - Verrou global `running` posé APRÈS enregistrement de la demande en file,
 *   libéré par bot_runner.py dans un bloc finally.
 * - Sécurité webhook via header X-Telegram-Bot-Api-Secret-Token.
 *
 * SCHEMA DES CLÉS KV :
 *   sub:<chat_id>            → abonné (valeur JSON)
 *   cd:<chat_id>:<commande>  → cooldown (timestamp d'expiration)
 *   running                  → timestamp de démarrage du job courant (TTL 22 min)
 *   queue:<uuid>             → demande en attente (JSON, TTL 2h)
 *   queue_index              → tableau JSON des UUIDs en attente (ordre FIFO)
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

// TTL de la clé running : 22 minutes (> durée max d'un job GitHub Actions = 20 min)
const RUNNING_TTL_SEC = 1320;
// TTL d'une entrée de file : 2 heures
const QUEUE_TTL_SEC = 7200;
// Nombre maximum de tentatives par demande
const MAX_TENTATIVES = 2;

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

/** Génère un UUID v4 aléatoire simple. */
function uuidv4() {
  return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (c) => {
    const r = (Math.random() * 16) | 0;
    const v = c === "x" ? r : (r & 0x3) | 0x8;
    return v.toString(16);
  });
}

/** Envoie un message Telegram avec mode HTML. */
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

/**
 * Enregistre une demande dans la file KV FIFO.
 * Chaque demande a un identifiant unique et stocke toutes ses métadonnées.
 * @returns {string} L'identifiant UUID de la demande créée.
 */
async function enregistrerDemande(kv, chatId, commande, limite, duree) {
  const id = uuidv4();
  const demande = {
    id,
    chat_id: String(chatId),
    commande,
    limite,
    duree,
    ts: Date.now(),
    tentatives: 0,
  };

  // 1. Écrire l'entrée individuelle de la demande
  await kv.put(`queue:${id}`, JSON.stringify(demande), { expirationTtl: QUEUE_TTL_SEC });

  // 2. Ajouter à l'index FIFO
  let index = [];
  const indexRaw = await kv.get("queue_index");
  if (indexRaw) {
    try {
      index = JSON.parse(indexRaw);
    } catch (_) {
      index = [];
    }
  }
  index.push(id);
  await kv.put("queue_index", JSON.stringify(index), { expirationTtl: QUEUE_TTL_SEC });

  return id;
}

/**
 * Déclenche un dispatch GitHub pour la première demande de la file.
 * @returns {boolean} true si le dispatch a réussi.
 */
async function declencher_prochaine_demande(env, demande) {
  if (!env.GITHUB_TOKEN || !env.GITHUB_REPOSITORY) {
    console.error("Configuration GitHub manquante");
    return false;
  }

  const eventType = WORKFLOW_EVENTS[demande.commande];
  if (!eventType) {
    console.error("Commande inconnue dans la file :", demande.commande);
    return false;
  }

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
        client_payload: {
          chat_id: demande.chat_id,
          command: demande.commande,
          limite: demande.limite,
          duree: demande.duree,
          queue_id: demande.id,
        },
      }),
    }
  );

  return ghResponse.ok;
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
            await env.SUBSCRIBERS.delete(`sub:${String(chatId)}`);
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
            `sub:${String(chatId)}`,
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
          await env.SUBSCRIBERS.delete(`sub:${String(chatId)}`);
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

      if (!env.SUBSCRIBERS) {
        // KV non configuré : dispatch direct sans file
        const dispatched = await declencher_prochaine_demande(env, {
          id: uuidv4(),
          chat_id: String(chatId),
          commande: commandeBrute,
          limite,
          duree,
          tentatives: 0,
        });
        if (dispatched) {
          await repondre(env, chatId, "⏳ Traitement en cours, tu recevras le résultat ici.");
        } else {
          await repondre(env, chatId, "❌ Erreur lors du lancement du traitement. Merci de réessayer.");
        }
        return Response.json({ ok: true });
      }

      // 4. Anti-Abus : Cooldown individuel dans KV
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

      // 5. Enregistrement de la demande dans la file AVANT toute autre opération.
      //    Même si le job est déjà en cours, la demande est persistée avec un ID unique.
      const demandeId = await enregistrerDemande(
        env.SUBSCRIBERS,
        chatId,
        commandeBrute,
        limite,
        duree
      );

      // Poser le cooldown immédiatement après enregistrement
      const ttlCooldown = commandeBrute === "veille" ? 600 : 1800;
      await env.SUBSCRIBERS.put(
        cleCooldown,
        String(Date.now() + ttlCooldown * 1000),
        { expirationTtl: ttlCooldown }
      );

      // 6. Vérifier si un job est déjà actif (avec détection de verrou expiré/obsolète)
      let runningActif = false;
      const runningRaw = await env.SUBSCRIBERS.get("running");
      if (runningRaw) {
        try {
          const runningData = JSON.parse(runningRaw);
          const ageSec = (Date.now() - (runningData.ts || 0)) / 1000;
          if (ageSec < RUNNING_TTL_SEC) {
            runningActif = true;
          } else {
            // Verrou obsolète non encore purgé par Cloudflare KV
            await env.SUBSCRIBERS.delete("running");
          }
        } catch (_) {
          const ts = parseInt(runningRaw, 10);
          if (!isNaN(ts) && (Date.now() - ts) / 1000 < RUNNING_TTL_SEC) {
            runningActif = true;
          } else {
            await env.SUBSCRIBERS.delete("running");
          }
        }
      }

      if (runningActif) {
        // La demande est en file — elle sera traitée après le job courant.
        await repondre(
          env,
          chatId,
          "⏳ <b>Un traitement est déjà en cours d'exécution.</b>\nTa demande a été enregistrée et sera traitée dès la fin du traitement actuel !"
        );
        return Response.json({ ok: true });
      }

      // 7. Pas de job actif : poser le verrou et déclencher GitHub Actions
      //    On retire la demande de l'index (elle est maintenant "dispatched")
      await env.SUBSCRIBERS.put("running", JSON.stringify({
        queue_id: demandeId,
        ts: Date.now(),
      }), { expirationTtl: RUNNING_TTL_SEC });

      // Retirer de l'index de file (on traite cette demande maintenant)
      let index = [];
      const indexRaw = await env.SUBSCRIBERS.get("queue_index");
      if (indexRaw) {
        try {
          index = JSON.parse(indexRaw);
        } catch (_) {
          index = [];
        }
      }
      const nouvelIndex = index.filter((id) => id !== demandeId);
      if (nouvelIndex.length > 0) {
        await env.SUBSCRIBERS.put("queue_index", JSON.stringify(nouvelIndex), { expirationTtl: QUEUE_TTL_SEC });
      } else {
        await env.SUBSCRIBERS.delete("queue_index");
      }

      const demande = {
        id: demandeId,
        chat_id: String(chatId),
        commande: commandeBrute,
        limite,
        duree,
        tentatives: 0,
      };

      const dispatched = await declencher_prochaine_demande(env, demande);
      if (!dispatched) {
        // Échec du dispatch : libérer le verrou et supprimer l'entrée de file
        await env.SUBSCRIBERS.delete("running");
        await env.SUBSCRIBERS.delete(`queue:${demandeId}`);
        await repondre(
          env,
          chatId,
          "❌ Erreur lors du lancement du traitement sur les serveurs. Merci de réessayer dans un instant."
        );
        return Response.json({ ok: true });
      }

      await repondre(env, chatId, "⏳ Traitement en cours, tu recevras le résultat ici.");
      return Response.json({ ok: true });

    } catch (err) {
      console.error("Erreur générale Worker :", err);
      return Response.json({ ok: true });
    }
  },
};