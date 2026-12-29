// DEV/PREVIEW-ONLY Astro integration that mints a local Supabase identity token at
// /api/auth-token. In production that path is the Cloudflare Pages Function
// (functions/api/auth-token.js) which verifies the CF Access JWT; locally there is no CF
// Access, so this fills the gap for LOCAL DEV ONLY — it mints the SAME ES256 token the prod
// Function would, from the operator's local signing key, so `astro dev` can exercise the
// comment layer against the live gated table.
//
// WHY THIS IS SAFE:
//   • Registered ONLY via the astro:server:setup hook (dev + `astro preview`), which adds Vite
//     middleware. A real `astro build` never runs this hook, so the endpoint cannot exist in a
//     deployed artifact.
//   • Minting needs the signing key, which lives on the operator's laptop
//     (in its Keychain; gtm's scripts/lib/signing-key.mjs finds it), never in the bundle. No key → 401,
//     exactly like prod with no CF Access, so a keyless machine sees the secure empty default.
//   • The minted token is a genuinely valid @earlbear.com identity (JWKS-verifiable) — it does
//     NOT weaken RLS; it self-issues the identity CF Access would have vouched for.
//
// Mirrors gtm's vite-plugins/dev-auth-token.ts, re-expressed as an Astro integration and using
// the shared @earlbear/auth-server mint. Identity defaults to EB_DEV_LOGIN_EMAIL (or
// dev@earlbear.com).
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import type { AstroIntegration } from 'astro';
import { parseSigningJWK, signSupabaseJWT } from '@earlbear/auth-server';

const PATH = '/api/auth-token';

// gtm owns the shared key, so its helper is the one place that knows where the key is kept.
const FINDER = '../earlbear-agentic-workflow/scripts/lib/signing-key.mjs';

async function loadSigningJWK(root: string) {
  const { signingKeyText } = await import(/* @vite-ignore */ pathToFileURL(resolve(root, FINDER)).href);
  const key = signingKeyText(root);
  if (!key) throw new Error('no signing key'); // the handler turns any failure here into its 401
  return parseSigningJWK(key);
}

// A Connect-style middleware (req, res, next) added to Astro's dev Vite server.
function makeHandler(root: string) {
  return async (req: any, res: any, next: () => void) => {
    const url = req.url || '';
    if (!url.startsWith(PATH)) return next();

    const email = (process.env.EB_DEV_LOGIN_EMAIL || 'dev@earlbear.com').toLowerCase();
    const json = (status: number, body: unknown) => {
      res.statusCode = status;
      res.setHeader('Content-Type', 'application/json; charset=utf-8');
      res.setHeader('Cache-Control', 'no-store');
      res.end(JSON.stringify(body));
    };

    let jwk;
    try {
      jwk = await loadSigningJWK(root);
    } catch {
      // No signing key on this machine → behave like prod with no session: 401, secure empty.
      return json(401, { error: 'no local signing key (make signing-key-status) — dev auto-login off' });
    }

    try {
      const { token, expires_at } = await signSupabaseJWT(email, jwk);
      // Loud breadcrumb so a DEV identity is never minted silently.
      console.log(`[dev-auth-token] minted a DEV @earlbear.com token for ${email} (local only)`);
      json(200, { token, expires_at, email, dev: true });
    } catch (err: any) {
      json(500, { error: `dev mint failed: ${err?.message || err}` });
    }
  };
}

/** DEV/PREVIEW-ONLY: mint a local @earlbear.com token at /api/auth-token. Never in a real build. */
export function devAuthToken(): AstroIntegration {
  return {
    name: 'eb-dev-auth-token',
    hooks: {
      'astro:server:setup': ({ server }) => {
        server.middlewares.use(makeHandler(server.config.root));
      },
    },
  };
}
