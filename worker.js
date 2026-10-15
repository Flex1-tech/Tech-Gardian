/**
 * Cloudflare Worker pour Tech-Gardian.
 *
 * Bot Telegram PUBLIC pour la veille sur la ROBOTIQUE APPLIQUÉE À LA SANTÉ.
 *
 * ARCHITECTURE A :
 * - Clé individuelle par demande : req:<cache_key>:<timestamp>-<uuid>
 * - Aucun index global modifié par lecture-modification-écriture (évite les race conditions).
 * - Cache partagé de 6 heures : result:<cache_key> stockant les file_id Telegram (PDF / MP3).
 *   Si un résultat existe en cache, livraison instantanée sans relancer de calcul.
 * - Verrou de calcul dédié : inflight:<cache_key> (TTL 25 min).
 *   Permet d'isoler les calculs /veille et /podcast en parallèle tout en dédupliquant les demandes identiques.
 * - Déduplication : si un calcul équivalent est déjà en cours, la nouvelle demande est enregistrée
 *   et rattachée sans perdre son chat_id destinataire ni écraser les autres demandes.
 * - Livrables stricts :
 *   • /veille  : PDF final uniquement (+ récapitulatif Telegram). Aucun Markdown, JSON ou script.
 *   • /podcast : MP3 final uniquement (+ court résumé texte).
 * - Cron de récupération automatique : détecte les demandes orphelines, retente les dispatchs et
 *   assure la distribution des livrables non encore envoyés.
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

// Configuration des durées (TTL)
const CACHE_TTL_SEC = 21600;     // Cache partagé des résultats : 6 heures
const INFLIGHT_TTL_SEC = 1500;   // Calcul en cours : 25 minutes
const REQ_TTL_SEC = 86400;       // Enregistrement de demande : 24 heures
const MAX_ATTEMPTS = 3;          // Tentatives maximales de reprise

/** Génère un UUID v4 aléatoire simple. */
function uuidv4() {
  return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (c) => {
    const r = (Math.random() * 16) | 0;
    const v = c === "x" ? r : (r & 0x3) | 0x8;
    return v.toString(16);
  });
}

/** Calcule la clé canonique de cache partagé selon tous les paramètres déterminants. */
function calculerCacheKey(commande, limite = 15, duree = 12, theme = "robotique_sante", version = "v1") {
  if (commande === "veille" || commande === "report") {
    return `veille:${version}:th=${theme}:lim=${limite}`;
  }
  if (commande === "podcast") {
    return `podcast:${version}:th=${theme}:dur=${duree}`;
  }
  return `both:${version}:th=${theme}:lim=${limite}:dur=${duree}`;
}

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

/** Envoie un message texte Telegram avec mise en forme HTML. */
async function repondre(env, chatId, texte) {
  if (!env.TELEGRAM_BOT_TOKEN) return false;
  try {
    const res = await fetch(`https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/sendMessage`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        chat_id: chatId,
        text: texte,
        parse_mode: "HTML",
        disable_web_page_preview: true,
      }),
    });
    return res.ok;
  } catch (err) {
    console.error("Erreur sendMessage :", err);
    return false;
  }
}

/** Envoie un document (PDF) Telegram via file_id. */
async function envoyerDocument(env, chatId, fileId, caption = "") {
  if (!env.TELEGRAM_BOT_TOKEN || !fileId) return false;
  try {
    const res = await fetch(`https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/sendDocument`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        chat_id: chatId,
        document: fileId,
        caption: caption.slice(0, 1024),
        parse_mode: "HTML",
      }),
    });
    return res.ok;
  } catch (err) {
    console.error("Erreur sendDocument :", err);
    return false;
  }
}

/** Envoie un audio (MP3) Telegram via file_id. */
async function envoyerAudio(env, chatId, fileId, caption = "") {
  if (!env.TELEGRAM_BOT_TOKEN || !fileId) return false;
  try {
    const res = await fetch(`https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/sendAudio`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        chat_id: chatId,
        audio: fileId,
        caption: caption.slice(0, 1024),
        parse_mode: "HTML",
        title: "Veille Robotique & Santé",
        performer: "Tech-Gardian (Camille & Idriss)",
      }),
    });
    return res.ok;
  } catch (err) {
    console.error("Erreur sendAudio :", err);
    return false;
  }
}

/**
 * Enregistre une demande indépendante dans KV sous Architecture A.
 * Clé : req:<cache_key>:<timestamp>-<uuid>
 */
async function creerDemande(kv, cacheKey, chatId, commande, limite, duree) {
  const id = uuidv4();
  const ts = Date.now();
  const reqKey = `req:${cacheKey}:${ts}-${id}`;
  const payload = {
    id,
    cache_key: cacheKey,
    type: commande,
    params: { limite, duree },
    chat_id: String(chatId),
    status: "queued",
    attempts: 0,
    created_at: ts,
    updated_at: ts,
    job_id: null,
    delivery: null,
  };
  await kv.put(reqKey, JSON.stringify(payload), { expirationTtl: REQ_TTL_SEC });
  return { reqKey, payload };
}

/**
 * Déclenche un dispatch GitHub Actions pour un calcul donné.
 */
async function declencherDispatch(env, commande, cacheKey, chatId, reqId, limite, duree) {
  if (!env.GITHUB_TOKEN || !env.GITHUB_REPOSITORY) {
    console.error("Configuration GitHub manquante (GITHUB_TOKEN ou GITHUB_REPOSITORY)");
    return false;
  }

  const eventType = WORKFLOW_EVENTS[commande];
  if (!eventType) {
    console.error("Type d'événement inconnu pour la commande :", commande);
    return false;
  }

  try {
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
            chat_id: String(chatId),
            command: commande,
            limite: limite,
            duree: duree,
            cache_key: cacheKey,
            req_id: reqId,
          },
        }),
      }
    );

    return ghResponse.ok;
  } catch (err) {
    console.error("Erreur appel repository_dispatch GitHub :", err);
    return false;
  }
}

/**
 * Vérifie auprès de l'API GitHub si un workflow correspondant exactement à la cache_key est en cours ou en attente.
 * S'appuie sur le run-name configuré dans tech-gardian.yml qui nomme chaque run d'après client_payload.cache_key.
 * Récupère à la fois les runs 'in_progress' et 'queued' pour ne pas relancer un calcul déjà en file d'attente GitHub.
 */
async function verifierRunGitHubActif(env, commande, cacheKey) {
  if (!env.GITHUB_TOKEN || !env.GITHUB_REPOSITORY || !cacheKey) return null;
  try {
    // Récupérer les 20 runs les plus récents sans restreindre au seul statut in_progress (inclut queued)
    const res = await fetch(
      `https://api.github.com/repos/${env.GITHUB_REPOSITORY}/actions/runs?per_page=20`,
      {
        headers: {
          Authorization: `Bearer ${env.GITHUB_TOKEN}`,
          Accept: "application/vnd.github+json",
          "User-Agent": "tech-gardian-worker",
        },
      }
    );
    if (!res.ok) {
      console.warn(`API GitHub a retourné le statut HTTP ${res.status}. État indéterminé.`);
      return null;
    }
    const data = await res.json();
    const runs = data.workflow_runs || [];

    return runs.some((r) => {
      // 1. Statut actif : soit en cours d'exécution sur un runner, soit en file d'attente
      const statutActif = r.status === "in_progress" || r.status === "queued";
      // 2. Correspondance exacte sur la clé de cache (titrée via run-name dans le workflow)
      const matchExact = r.display_title === cacheKey;
      return matchExact && statutActif;
    });
  } catch (err) {
    console.warn("Impossible de vérifier l'état des runs GitHub (erreur réseau) :", err);
    return null;
  }
}

/**
 * Tâche de récupération automatique des demandes orphelines ou échouées.
 * Détecte les demandes non livrées, les calculs bloqués et les résultats prêts.
 * Protégée contre les exécutions concurrentes du cron via un bail dédié.
 */
async function recupererDemandesOrphelines(env) {
  if (!env.SUBSCRIBERS) return { traitees: 0, relancees: 0, livrees: 0 };

  // Verrou d'exclusion mutuelle entre deux exécutions concurrentes du cron (TTL 5 min)
  const cronLockKey = "lock:cron_recovering";
  const cronLock = await env.SUBSCRIBERS.get(cronLockKey);
  if (cronLock) {
    console.log("Un cron de récupération est déjà en cours d'exécution. Fin anticipée.");
    return { statut: "ignore", raison: "cron_deja_actif" };
  }
  await env.SUBSCRIBERS.put(cronLockKey, String(Date.now()), { expirationTtl: 300 });

  let traitees = 0;
  let relancees = 0;
  let livrees = 0;

  try {
    const liste = await env.SUBSCRIBERS.list({ prefix: "req:" });
    const cles = liste.keys || [];

    for (const cleObj of cles) {
      traitees++;
      const cle = cleObj.name;
      const raw = await env.SUBSCRIBERS.get(cle);
      if (!raw) continue;

      let dem;
      try {
        dem = JSON.parse(raw);
      } catch (_) {
        continue;
      }

      // Demandes déjà finalisées : aucune action
      if (dem.status === "completed" || dem.status === "failed") {
        continue;
      }

      const cacheKey = dem.cache_key;
      const chatId = dem.chat_id;

      // 1. Vérifier si le résultat est devenu disponible dans result:<cache_key>
      const rawCache = await env.SUBSCRIBERS.get(`result:${cacheKey}`);
      if (rawCache) {
        try {
          const resCache = JSON.parse(rawCache);
          let okLivraison = false;
          if (dem.type === "veille" && resCache.pdf_file_id) {
            okLivraison = await envoyerDocument(
              env,
              chatId,
              resCache.pdf_file_id,
              "📄 <b>Rapport PDF (récupération) : Robotique appliquée à la santé</b>"
            );
          } else if (dem.type === "podcast" && resCache.audio_file_id) {
            okLivraison = await envoyerAudio(
              env,
              chatId,
              resCache.audio_file_id,
              "🎧 <b>Podcast (récupération) : Robotique appliquée à la santé</b>"
            );
          }

          if (okLivraison) {
            dem.status = "completed";
            dem.updated_at = Date.now();
            dem.delivery = { ts: Date.now(), mode: "recovery_cached" };
            await env.SUBSCRIBERS.put(cle, JSON.stringify(dem), { expirationTtl: REQ_TTL_SEC });
            livrees++;
            continue;
          }
        } catch (e) {
          console.error("Erreur traitement cache en récupération :", e);
        }
      }

      // 2. Vérifier les demandes en attente, en cours ou ayant échoué au dispatch
      const ageMin = (Date.now() - (dem.created_at || Date.now())) / 60000;
      const statutsEligibles = ["queued", "running", "dispatch_failed"];

      if (ageMin > 10 && statutsEligibles.includes(dem.status)) {
        // Vérifier si un calcul local inflight est encore valide
        const rawInflight = await env.SUBSCRIBERS.get(`inflight:${cacheKey}`);
        let inflightLocalActif = false;
        if (rawInflight) {
          try {
            const ifData = JSON.parse(rawInflight);
            if ((Date.now() - (ifData.ts || 0)) / 1000 < INFLIGHT_TTL_SEC) {
              inflightLocalActif = true;
            }
          } catch (_) {}
        }

        // Vérifier si un runner GitHub Actions est encore réellement actif pour ce calcul
        const runnerGitHubActif = await verifierRunGitHubActif(env, dem.type, cacheKey);

        if (runnerGitHubActif === true) {
          // Le job tourne encore sur GitHub : prolonger le bail inflight et NE PAS relancer
          console.log(`Job GitHub actif détecté pour ${cacheKey} : prolongation du bail inflight.`);
          await env.SUBSCRIBERS.put(
            `inflight:${cacheKey}`,
            JSON.stringify({ job_id: dem.id, ts: Date.now(), source: "lease_extended" }),
            { expirationTtl: INFLIGHT_TTL_SEC }
          );
          continue;
        }

        if (runnerGitHubActif === null && ageMin < 25) {
          // État indéterminé (erreur réseau GitHub / token) : temporisation de sécurité pour ne pas relancer en double
          console.warn(`État GitHub indéterminé pour ${cacheKey} : temporisation sécurisée (âge: ${Math.round(ageMin)} min).`);
          continue;
        }

        // Si aucun runner n'est actif et aucun inflight local valide : relance bornée
        if (!inflightLocalActif && dem.attempts < MAX_ATTEMPTS) {
          dem.attempts = (dem.attempts || 0) + 1;
          dem.updated_at = Date.now();
          dem.status = "queued";

          await env.SUBSCRIBERS.put(
            `inflight:${cacheKey}`,
            JSON.stringify({ job_id: dem.id, ts: Date.now() }),
            { expirationTtl: INFLIGHT_TTL_SEC }
          );

          const ok = await declencherDispatch(
            env,
            dem.type,
            cacheKey,
            chatId,
            dem.id,
            dem.params?.limite || 15,
            dem.params?.duree || 12
          );

          if (ok) {
            dem.status = "running";
            relancees++;
          } else {
            dem.status = "dispatch_failed";
          }
          await env.SUBSCRIBERS.put(cle, JSON.stringify(dem), { expirationTtl: REQ_TTL_SEC });

        } else if (dem.attempts >= MAX_ATTEMPTS) {
          // Nombre maximal de tentatives atteint : marquage définitif en échec
          dem.status = "failed";
          dem.updated_at = Date.now();
          await env.SUBSCRIBERS.put(cle, JSON.stringify(dem), { expirationTtl: REQ_TTL_SEC });
          await repondre(
            env,
            chatId,
            "❌ <b>Délai dépassé :</b> Votre demande n'a pas pu être complétée après plusieurs tentatives. Veuillez relancer la commande ultérieurement."
          );
        }
      }
    }
  } catch (err) {
    console.error("Erreur récupération demandes orphelines :", err);
  } finally {
    // Libération du verrou du cron
    try {
      await env.SUBSCRIBERS.delete(cronLockKey);
    } catch (_) {}
  }

  return { traitees, relancees, livrees };
}

export default {
  /** Gestionnaire d'exécution planifiée (Cloudflare Cron Trigger, ex: toutes les 10 min). */
  async scheduled(event, env, ctx) {
    console.log("Exécution du cron de récupération automatique...");
    const stats = await recupererDemandesOrphelines(env);
    console.log("Récupération terminée :", stats);
  },

  /** Gestionnaire HTTP pour le Webhook Telegram et la surveillance. */
  async fetch(request, env, ctx) {
    const url = new URL(request.url);

    // Endpoint de surveillance / santé
    if (request.method === "GET") {
      if (url.pathname === "/cron/recover") {
        const stats = await recupererDemandesOrphelines(env);
        return Response.json({ statut: "ok", action: "recuperation", stats });
      }

      return Response.json({
        statut: "ok",
        service: "tech-gardian-bot",
        theme: "robotique_sante",
        commandes: Object.keys(COMMANDES),
        architecture: "A (cle-par-demande + cache-6h)",
      });
    }

    if (request.method !== "POST") {
      return new Response("Méthode non autorisée", { status: 405 });
    }

    // Vérification de sécurité du jeton webhook Telegram
    const secretEntrant = request.headers.get("X-Telegram-Bot-Api-Secret-Token");
    if (env.TELEGRAM_WEBHOOK_SECRET && secretEntrant !== env.TELEGRAM_WEBHOOK_SECRET) {
      return new Response("Accès non autorisé", { status: 401 });
    }

    // Toujours renvoyer 200 à Telegram pour accuser réception
    try {
      const update = await request.json();

      // 1. Événements d'adhésion / exclusion du bot (my_chat_member)
      if (update.my_chat_member) {
        const mcm = update.my_chat_member;
        const newStatus = mcm.new_chat_member?.status;
        const chatId = mcm.chat?.id;
        if (chatId && (newStatus === "kicked" || newStatus === "left")) {
          if (env.SUBSCRIBERS) {
            await env.SUBSCRIBERS.delete(`sub:${String(chatId)}`);
            await env.SUBSCRIBERS.delete(String(chatId));
            console.log(`Bot bloqué ou retiré du chat ${chatId} : désabonnement.`);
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

      // Ignorer les messages simples sans commande
      if (!texteComplet.startsWith("/")) {
        return Response.json({ ok: true });
      }

      // 2. Commandes directes sans calcul lourd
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

      // Seules les commandes /veille et /podcast continuent vers le pipeline
      const eventType = WORKFLOW_EVENTS[commandeBrute];
      if (!eventType) {
        await repondre(
          env,
          chatId,
          "❓ Commande non reconnue. Tape <code>/help</code> pour voir la liste des commandes."
        );
        return Response.json({ ok: true });
      }

      // 3. Validation et bornage des paramètres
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
        // Mode secours direct si KV non configuré
        const dispatched = await declencherDispatch(env, commandeBrute, "direct", chatId, uuidv4(), limite, duree);
        if (dispatched) {
          await repondre(env, chatId, "⏳ Traitement en cours sur les serveurs, tu recevras le résultat ici.");
        } else {
          await repondre(env, chatId, "❌ Erreur lors du lancement du traitement. Merci de réessayer.");
        }
        return Response.json({ ok: true });
      }

      // 4. Clé de cache partagée unique déterminée par les paramètres complets
      const cacheKey = calculerCacheKey(commandeBrute, limite, duree);

      // 5. VÉRIFICATION DU CACHE PARTAGÉ (< 6 HEURES)
      const rawCache = await env.SUBSCRIBERS.get(`result:${cacheKey}`);
      if (rawCache) {
        try {
          const resCache = JSON.parse(rawCache);
          const ageSec = (Date.now() - (resCache.generated_at || 0)) / 1000;
          if (ageSec < CACHE_TTL_SEC) {
            let livreDirect = false;

            if (commandeBrute === "veille" && resCache.pdf_file_id) {
              livreDirect = await envoyerDocument(
                env,
                chatId,
                resCache.pdf_file_id,
                "📄 <b>Rapport PDF : Robotique appliquée à la santé</b>\n<i>(Résultat récent disponible immédiatement)</i>"
              );
            } else if (commandeBrute === "podcast" && resCache.audio_file_id) {
              livreDirect = await envoyerAudio(
                env,
                chatId,
                resCache.audio_file_id,
                "🎧 <b>Podcast : Robotique appliquée à la santé</b>\n<i>(Résultat récent disponible immédiatement)</i>"
              );
            }

            if (livreDirect) {
              // Enregistrer la demande comme complétée immédiatement
              const reqId = uuidv4();
              await env.SUBSCRIBERS.put(
                `req:${cacheKey}:${Date.now()}-${reqId}`,
                JSON.stringify({
                  id: reqId,
                  cache_key: cacheKey,
                  type: commandeBrute,
                  params: { limite, duree },
                  chat_id: String(chatId),
                  status: "completed",
                  attempts: 1,
                  created_at: Date.now(),
                  updated_at: Date.now(),
                  delivery: { cached: true, ts: Date.now() },
                }),
                { expirationTtl: REQ_TTL_SEC }
              );

              return Response.json({ ok: true });
            }
          }
        } catch (e) {
          console.warn("Lecture du cache KV échouée, relance normale :", e);
        }
      }

      // 6. ENREGISTREMENT DE LA DEMANDE INDÉPENDANTE (Architecture A)
      const { reqKey, payload: demande } = await creerDemande(
        env.SUBSCRIBERS,
        cacheKey,
        chatId,
        commandeBrute,
        limite,
        duree
      );

      // 7. VÉRIFICATION DU CALCUL EN COURS (inflight:<cache_key>)
      const rawInflight = await env.SUBSCRIBERS.get(`inflight:${cacheKey}`);
      let inflightActif = false;
      if (rawInflight) {
        try {
          const ifData = JSON.parse(rawInflight);
          const ageSec = (Date.now() - (ifData.ts || 0)) / 1000;
          if (ageSec < INFLIGHT_TTL_SEC) {
            inflightActif = true;
          } else {
            // Verrou expiré : suppression propre
            await env.SUBSCRIBERS.delete(`inflight:${cacheKey}`);
          }
        } catch (_) {
          await env.SUBSCRIBERS.delete(`inflight:${cacheKey}`);
        }
      }

      if (inflightActif) {
        // Demande rattachée au calcul en cours : pas de double lancement de job
        await repondre(
          env,
          chatId,
          `⏳ <b>Calcul déjà en cours :</b> Un traitement équivalent pour <code>/${commandeBrute}</code> est actif.\n` +
          "Ta demande a été rattachée et tu recevras ton livrable dès la fin de la génération !"
        );
        return Response.json({ ok: true });
      }

      // 8. AUCUN CALCUL EN COURS : POSER INFLIGHT ET DÉCLENCHER GITHUB ACTIONS
      await env.SUBSCRIBERS.put(
        `inflight:${cacheKey}`,
        JSON.stringify({
          job_id: demande.id,
          ts: Date.now(),
        }),
        { expirationTtl: INFLIGHT_TTL_SEC }
      );

      const dispatched = await declencherDispatch(
        env,
        commandeBrute,
        cacheKey,
        chatId,
        demande.id,
        limite,
        duree
      );

      if (!dispatched) {
        // En cas d'échec de dispatch, libérer le verrou et marquer l'état
        await env.SUBSCRIBERS.delete(`inflight:${cacheKey}`);
        demande.status = "dispatch_failed";
        demande.updated_at = Date.now();
        await env.SUBSCRIBERS.put(reqKey, JSON.stringify(demande), { expirationTtl: REQ_TTL_SEC });

        await repondre(
          env,
          chatId,
          "⚠️ <b>Lancement différé :</b> Les serveurs de traitement sont temporairement occupés.\n" +
          "Ta demande reste enregistrée et sera reprise automatiquement dès qu'un créneau se libère."
        );
        return Response.json({ ok: true });
      }

      // Succès du dispatch : mise à jour de l'état
      demande.status = "running";
      demande.attempts = 1;
      demande.updated_at = Date.now();
      await env.SUBSCRIBERS.put(reqKey, JSON.stringify(demande), { expirationTtl: REQ_TTL_SEC });

      const detail = commandeBrute === "veille" ? `rapport PDF (${limite} articles)` : `podcast audio MP3 (~${duree} min)`;
      await repondre(
        env,
        chatId,
        `⏳ <b>Traitement lancé :</b> Génération de votre ${detail} en cours.\n` +
        "Vous recevrez votre fichier directement ici dès sa finalisation !"
      );

      return Response.json({ ok: true });

    } catch (err) {
      console.error("Erreur générale Worker :", err);
      return Response.json({ ok: true });
    }
  },
};