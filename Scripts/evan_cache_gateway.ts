// Worker-only immutable shared cache. No user JWT, text, or audio is logged.
// Replace the digest during deployment; the credential itself stays outside Git.
const tokenDigest = "__TOKEN_DIGEST__";
const bucket = "evan-shared-cache-v1";
const base = Deno.env.get("SUPABASE_URL")!;
const secret = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY")!;
const auth = {Authorization: `Bearer ${secret}`, apikey: secret};
const limit = 8_000_000;
const json = (v: unknown, status = 200) => new Response(JSON.stringify(v), {
  status, headers: {"Content-Type": "application/json", "Cache-Control": "no-store"}});
async function digest(bytes: Uint8Array) {
  return Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", bytes)))
    .map(b => b.toString(16).padStart(2, "0")).join("");
}
Deno.serve(async req => {
  try {
    const token = req.headers.get("x-evan-cache-token") || "";
    if (token.length !== 64) return json({error: "unauthorized"}, 401);
    const actual = await digest(new TextEncoder().encode(token));
    let difference = 0;
    for (let i=0;i<64;i++) difference |= actual.charCodeAt(i)^tokenDigest.charCodeAt(i);
    if (difference) return json({error: "unauthorized"}, 401);
    const query = new URL(req.url).searchParams;
    if (req.method === "POST" && query.get("action") === "init") {
      let response = await fetch(`${base}/storage/v1/bucket/${bucket}`, {headers: auth});
      if (response.status === 404 || response.status === 400) {
        const created = await fetch(`${base}/storage/v1/bucket`, {method: "POST",
          headers: {...auth, "Content-Type": "application/json"},
          body: JSON.stringify({id: bucket, name: bucket, public: false,
            file_size_limit: limit, allowed_mime_types: ["application/json"]})});
        if (!created.ok) return json({error: "bucket creation failed"}, 502);
        response = await fetch(`${base}/storage/v1/bucket/${bucket}`, {headers: auth});
      }
      const config = await response.json();
      if (!response.ok || config.public !== false || config.file_size_limit !== limit)
        return json({error: "bucket configuration differs"}, 409);
      return json({bucket, public: false});
    }
    const key = query.get("key") || "";
    if (!/^[a-f0-9]{64}$/.test(key)) return json({error: "invalid key"}, 400);
    const url = `${base}/storage/v1/object/${bucket}/${key.slice(0,2)}/${key}.json`;
    if (req.method === "POST") {
      const size = Number(req.headers.get("content-length"));
      if (!(size > 0 && size <= limit)) return json({error: "invalid size"}, 413);
      const bytes = new Uint8Array(await req.arrayBuffer());
      if (bytes.length !== size) return json({error: "size mismatch"}, 400);
      const value = JSON.parse(new TextDecoder().decode(bytes));
      if (value.schema !== 1 || value.receipt?.key !== key ||
          value.receipt?.review_status !== "unreviewed" || typeof value.wav !== "string")
        return json({error: "invalid envelope"}, 400);
      const uploaded = await fetch(url, {method: "POST", headers: {...auth,
        "Content-Type": "application/json", "x-upsert": "false"}, body: bytes});
      if (!uploaded.ok) {
        const error = await uploaded.json();
        if (error.error !== "Duplicate" && error.code !== "Duplicate" && error.statusCode !== "409")
          return json({error: "storage write failed"}, 502);
      }
    } else if (req.method !== "GET") return json({error: "method"}, 405);
    const stored = await fetch(url, {headers: auth});
    if (!stored.ok) {
      const error = await stored.json();
      if (stored.status === 404 || error.statusCode === "404" || error.code === "NoSuchKey" || error.error === "not_found")
        return json({error: "missing"}, 404);
      return json({error: "storage read failed"}, 502);
    }
    return new Response(stored.body, {headers: {"Content-Type": "application/json", "Cache-Control": "no-store"}});
  } catch { return json({error: "cache request failed"}, 400); }
});
