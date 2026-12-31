// Cloudflare Worker: Discord Interactions endpoint for Project Tracker.
//
// Why: the the hosting provider origin sits behind Imunify360 WebShield, which
// answers non-browser clients (Discord's PING included) with a
// JavaScript splash page, so Discord never reaches the CGI and the
// Developer Portal rejects the Interactions Endpoint URL. This Worker
// terminates the endpoint at Cloudflare instead: it verifies the
// Ed25519 signature and answers PING / Entry Point itself, without
// calling the origin at all. The endpoint is stateless, so nothing
// else is needed.
//
// Setup (Cloudflare dashboard, zone example.com):
//   1. Workers & Pages > Create > Worker, paste this file, deploy.
//   2. Worker > Settings > Variables: DISCORD_PUBLIC_KEY =
//      (Developer Portal > Project Tracker > General Information >
//      Public Key; it is public information).
//   3. Worker > Settings > Domains & Routes > Add route:
//        example.com/api/project-tracker/interactions*
//      (zone example.com). The route intercepts before the
//      origin, so the URL registered in the Developer Portal stays
//      https://example.com/api/project-tracker/interactions
//   4. Developer Portal > General Information > Interactions
//      Endpoint URL: save the URL above (Discord sends a PING and
//      this Worker answers it).
//   5. Run set-entry-point-handler.py on the server to switch the
//      Entry Point handler to APP_HANDLER (needs DISCORD_BOT_TOKEN).
//
// Behaviour mirrors backend/app.py discord_interactions():
//   bad/missing signature -> 401, PING (type 1) -> {type:1},
//   PRIMARY_ENTRY_POINT (type 2, data.type 4) -> {type:12}
//   LAUNCH_ACTIVITY with no channel message, the pinned launch
//   button (MESSAGE_COMPONENT type 3, custom_id
//   "launch-project-tracker:<guild_id>" -- the server identifier
//   is attached to the button from the start and checked against
//   the interaction's guild_id; the bare legacy custom_id is
//   still accepted) and the DM reminder buttons (custom_id
//   "launch-project-tracker:<guild_id>:ticket:<id>:<n>",
//   "...:waiting:<n>", or "...:timeline:<n>" for a milestone DM
//   where Bnder is not introduced; destination in the custom_id,
//   never a browser URL) -> {type:12}, the DM deadline buttons
//   (custom_id "extend-deadline:<guild_id>:<ticket_id>:<days>")
//   defer ephemerally and forward to the origin, anything else
//   -> ephemeral
//   reply. Discord puts guild_id on the Activity launch URL and
//   the frontend uses it as the circle, so each server's button
//   opens that server's board.

function hexToBytes(hex) {
  if (typeof hex !== "string" || hex.length % 2 || /[^0-9a-f]/i.test(hex)) {
    return null;
  }
  const out = new Uint8Array(hex.length / 2);
  for (let i = 0; i < out.length; i++) {
    out[i] = parseInt(hex.substr(i * 2, 2), 16);
  }
  return out;
}

function json(obj, status = 200) {
  return new Response(JSON.stringify(obj), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    if (url.pathname.endsWith("/interactions/setup") ||
        url.pathname.endsWith("/interactions/launch-record")) {
      // Our own origin-forward subrequest came back here instead
      // of reaching the origin; fail fast instead of looping.
      return json({ error: "origin unreachable" }, 502);
    }
    if (!url.pathname.endsWith("/interactions")) {
      return json({ error: "not found" }, 404);
    }
    if (request.method !== "POST") {
      return json({ error: "method not allowed" }, 405);
    }
    const pub = hexToBytes((env.DISCORD_PUBLIC_KEY || "").trim());
    if (!pub || pub.length !== 32) {
      return json({ error: "DISCORD_PUBLIC_KEY not configured" }, 503);
    }
    const sig = hexToBytes(request.headers.get("x-signature-ed25519") || "");
    const ts = request.headers.get("x-signature-timestamp") || "";
    const body = await request.text();
    let ok = false;
    if (sig && sig.length === 64 && ts) {
      try {
        const key = await crypto.subtle.importKey(
          "raw", pub, { name: "Ed25519" }, false, ["verify"]);
        ok = await crypto.subtle.verify(
          "Ed25519", key, sig,
          new TextEncoder().encode(ts + body));
      } catch (e) {
        ok = false;
      }
    }
    if (!ok) {
      return json({ error: "invalid request signature" }, 401);
    }
    let payload;
    try {
      payload = JSON.parse(body || "{}");
    } catch (e) {
      return json({ error: "bad json" }, 400);
    }
    if (payload.type === 1) {           // PING
      return json({ type: 1 });
    }
    const data = payload.data || {};
    if (payload.type === 2 &&
        (data.name === "assign" || data.name === "discuss")) {
      // /assign (file a ticket: title + assignee only) and
      // /discuss (start a topic: title + body, inviting named
      // people/roles), for when launching the Activity just to
      // file something is the friction (2026-12-30). Defer
      // ephemerally and forward the raw signed interaction to
      // the origin, which verifies the signature again, checks
      // registration and the member-role gate, creates the
      // ticket/topic, and returns the result text (with the
      // Tracker / thread link) for the follow-up. There is no
      // Worker-side fallback: creating needs the origin's DB.
      if (!payload.guild_id || !payload.channel_id) {
        return json({ type: 4, data: {
          content: "このコマンドはサーバーのチャンネルで実行してください。",
          flags: 64 } });
      }
      const appId = payload.application_id;
      const token = payload.token;
      const work = (async () => {
        let result = null;
        try {
          const res = await fetch(
            "https://example.com/api/project-tracker" +
              "/command/interaction",
            { method: "POST",
              headers: {
                "Content-Type": "application/json",
                "x-signature-ed25519":
                  request.headers.get("x-signature-ed25519") || "",
                "x-signature-timestamp":
                  request.headers.get("x-signature-timestamp") || "",
              },
              body });
          result = await res.json().catch(() => null);
        } catch (e) {
          result = null;
        }
        const content = (result && result.detail) ||
          "サーバーに届きませんでした。時間をおいて" +
          "もう一度実行してください。";
        try {
          await fetch(
            `https://discord.com/api/v10/webhooks/${appId}/${token}` +
              "/messages/@original",
            { method: "PATCH",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ content,
                allowed_mentions: { parse: [] } }) });
        } catch (e) { /* follow-up is best-effort */ }
      })();
      if (ctx) ctx.waitUntil(work); else await work;
      return json({ type: 5, data: { flags: 64 } });
    }
    if (payload.type === 2 && data.name === "project-tracker-setup") {
      // Setup slash command (2026-12-29): only a server
      // administrator or a 管理者 role holder may run it; the
      // origin enforces that (it knows the per-server admin
      // role), so the Worker does not pre-block here. Defer
      // ephemerally, forward the raw signed interaction to the
      // origin -- it verifies the Discord signature again, so no
      // shared secret is needed -- and edit the follow-up with
      // the result. The origin registers the server and posts /
      // refreshes the explanation Embed + launch button in this
      // channel as the bot, pinned.
      if (!payload.guild_id || !payload.channel_id) {
        return json({ type: 4, data: {
          content: "このコマンドはサーバーのチャンネルで実行してください。",
          flags: 64 } });
      }
      const appId = payload.application_id;
      const token = payload.token;
      const followUp = async (content) => {
        try {
          await fetch(
            `https://discord.com/api/v10/webhooks/${appId}/${token}` +
              "/messages/@original",
            { method: "PATCH",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ content }) });
        } catch (e) { /* follow-up is best-effort */ }
      };
      const work = (async () => {
        let result = null;
        try {
          // Forward OUTSIDE this Worker's route
          // (interactions*): a subrequest under the route comes
          // back to this Worker instead of the origin.
          const res = await fetch(
            "https://example.com/api/project-tracker" +
              "/setup/interaction",
            { method: "POST",
              headers: {
                "Content-Type": "application/json",
                "x-signature-ed25519":
                  request.headers.get("x-signature-ed25519") || "",
                "x-signature-timestamp":
                  request.headers.get("x-signature-timestamp") || "",
              },
              body });
          result = await res.json().catch(() => null);
        } catch (e) {
          result = null;
        }
        if (result && result.ok) {
          await followUp(
            "セットアップが完了しました。このチャンネルに説明と" +
            "起動ボタンを設置しました" +
            (result.pinned ? "（ピン留め済み）" : "") + "。" +
            "共有ドライブやBnder APIキーは、起動後の" +
            "「管理者設定」タブで設定できます（未設定でも" +
            "チケット管理は使えます）。");
        } else if (result && result.detail) {
          await followUp(result.detail);
        } else {
          // Origin unreachable (the host's bot check answers
          // this Worker's subrequest with a JS splash page, so
          // registration never arrives): post the explanation
          // Embed + launch button as a public follow-up from
          // here instead. Registration then happens when a
          // server administrator first opens the Activity
          // (maybe_auto_register on the origin). Administrator
          // permission is checked here for this fallback; the
          // origin path also accepts a 管理者 role holder.
          let permissions = 0n;
          try {
            permissions = BigInt(
              (payload.member || {}).permissions || 0);
          } catch (e) { /* not an administrator */ }
          if (!(permissions & 0x8n)) {
            await followUp(
              "セットアップはサーバー管理者" +
              "（Administrator権限）を持つ人だけが実行できます。");
            return;
          }
          let posted = false;
          try {
            const res = await fetch(
              `https://discord.com/api/v10/webhooks/${appId}/${token}`,
              { method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                  embeds: [{
                    title: "プロジェクト管理ツール『Project Tracker』",
                    description:
                      "Bnder TaskManagerと連携した独自のプロジェクト管理" +
                      "ツールです。\n" +
                      "チームや自分の今やるべきことを見渡して管理します。" +
                      "アプリ上でチケットや議題の作成・編集もできます。" +
                      "設定したGoogle共有ドライブのファイルも、" +
                      "プレビュー、チェックアウト編集、整理ができます。",
                    fields: [
                      { name: "使い方",
                        value: "下の「起動」ボタンで、このチャンネルで" +
                               "Project Trackerが開きます。" },
                      { name: "管理者向け初期設定（任意）",
                        value: "起動後「管理者設定」タブで、共有ドライブ、" +
                               "Bnder APIキー、議題を拾うフォーラム、" +
                               "メンバーとして数えるロールを設定できます。" +
                               "未設定でもチケット管理はそのまま使えます。" },
                    ],
                  }],
                  components: [{
                    type: 1,
                    components: [{
                      type: 2, style: 1, label: "起動",
                      custom_id:
                        `launch-project-tracker:${payload.guild_id}`,
                    }],
                  }],
                  allowed_mentions: { parse: [] },
                }) });
            posted = res.ok;
          } catch (e) { /* reported below */ }
          await followUp(posted
            ? "説明と起動ボタンをこのチャンネルに投稿しました。" +
              "サーバーの登録は、管理者が「起動」ボタンから" +
              "最初に開いた時点で完了します。" +
              "ピン留めは手動でお願いします。"
            : "セットアップに失敗しました。時間をおいて" +
              "もう一度実行してください。");
        }
      })();
      if (ctx) ctx.waitUntil(work); else await work;
      return json({ type: 5, data: { flags: 64 } });
    }
    if (payload.type === 3 &&
        /^extend-deadline:\d+:\d+:(?:3|7)$/
          .test(data.custom_id || "")) {
      // DM reminder deadline buttons (「3日延ばす」「1週間延ばす」):
      // defer ephemerally and forward the raw signed interaction
      // to the origin, which verifies the signature again, checks
      // the pressing person is an assignee, extends the deadline
      // (Bnder-linked tickets sync through the existing update
      // path), and returns the result text for the follow-up.
      // No Worker-side fallback: extending needs the origin's DB.
      const appId = payload.application_id;
      const token = payload.token;
      const work = (async () => {
        let result = null;
        try {
          const res = await fetch(
            "https://example.com/api/project-tracker" +
              "/deadline/extend-interaction",
            { method: "POST",
              headers: {
                "Content-Type": "application/json",
                "x-signature-ed25519":
                  request.headers.get("x-signature-ed25519") || "",
                "x-signature-timestamp":
                  request.headers.get("x-signature-timestamp") || "",
              },
              body });
          result = await res.json().catch(() => null);
        } catch (e) {
          result = null;
        }
        const content = (result && result.detail) ||
          "サーバーに届きませんでした。時間をおいて" +
          "もう一度押してください。";
        try {
          await fetch(
            `https://discord.com/api/v10/webhooks/${appId}/${token}` +
              "/messages/@original",
            { method: "PATCH",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ content,
                allowed_mentions: { parse: [] } }) });
        } catch (e) { /* follow-up is best-effort */ }
      })();
      if (ctx) ctx.waitUntil(work); else await work;
      return json({ type: 5, data: { flags: 64 } });
    }
    if (payload.type === 2 && data.type === 4) {
      // PRIMARY_ENTRY_POINT: launch only, post nothing.
      return json({ type: 12 });
    }
    const launch = payload.type === 3 &&
      /^launch-project-tracker(?::(\d+)(?::(waiting|timeline|ticket:\d+(?::comment:\d+)?|page:(?:team|mine|files|admin)-(?:board|waiting|timeline|work|people|decisions))(?::\d+)?)?)?$/
        .exec(data.custom_id || "");
    if (launch) {
      // Launch button (pinned in the dashboard channel, or a DM
      // reminder button): launch here, without joining a voice
      // call. The guild identifier baked into the button must
      // match the guild the button was pressed in, when there is
      // one (a DM has none).
      if (launch[1] && payload.guild_id &&
          launch[1] !== String(payload.guild_id)) {
        return json({ type: 4, data: {
          content: "このボタンは別のサーバー用です", flags: 64 } });
      }
      // Record this exact button's destination at press time
      // (2026-12-29): Discord does not always hand the
      // custom_id to the Activity, so the frontend consumes the
      // recorded destination on a DM-context launch instead.
      // The pinned server button has no destination of its own
      // (launch[2] empty): forward that press too, as "board",
      // so the origin can bind a fresh share-link click to the
      // pressing person -- that press is the mobile route from
      // a shared ticket/comment link (guidance tap -> pinned
      // message -> Launch), and the interaction is the first
      // moment the person is known (2026-12-30). The origin
      // records nothing for a plain board press with no fresh
      // click, so DM destinations are not overwritten.
      // Needs LAUNCH_RECORD_SECRET set here and on the origin;
      // without it this is skipped and the DM-time pending
      // destination remains the fallback.
      if (launch[1] && env.LAUNCH_RECORD_SECRET && ctx) {
        const user = payload.user ||
          (payload.member && payload.member.user) || {};
        if (user.id) {
          ctx.waitUntil(fetch(
            "https://example.com/api/project-tracker" +
              "/launch-destination/record",
            { method: "POST",
              headers: { "Content-Type": "application/json",
                "x-launch-record-secret": env.LAUNCH_RECORD_SECRET },
              body: JSON.stringify({ discord_id: user.id,
                guild_id: launch[1], dest: launch[2] || "board" }) })
            .catch(() => {}));
        }
      }
      return json({ type: 12 });
    }
    return json({ type: 4, data: { content: "Project Tracker", flags: 64 } });
  },
};
