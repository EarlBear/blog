// Writes the shared staff sign-in key to a pipe, for `make wire-comment-secrets`, which puts it on the live site.
// Only the Mac's Keychain counts here: a key set in this shell (a test's) or left in a file may be an old one.
// One bare private EC P-256 key comes out, or nothing and exit 1. No error text is passed on when the key can't be
// parsed, because a JSON error quotes what it read.
import { pathToFileURL } from 'node:url';
import { resolve } from 'node:path';

const HELPER = '../../earlbear-agentic-workflow/scripts/lib/signing-key.mjs';
const NO_FILES_HERE = '/var/empty'; // the helper looks for a key file in the folder it is given

function stop(why) {
  console.error(`FAIL: ${why}. See: make signing-key-status`);
  process.exit(1);
}

if (process.stdout.isTTY) stop('this writes a private key, so not to a screen');
delete process.env.SUPABASE_SIGNING_KEY;
const { signingKeyText } = await import(pathToFileURL(resolve(import.meta.dirname, HELPER)).href);
let text;
try {
  text = signingKeyText(NO_FILES_HERE);
} catch (e) {
  stop(e.message); // the Keychain could not be read: names the reason, holds no key
}
if (!text) stop("the Mac's Keychain has no shared signing key");
let key;
try {
  const all = JSON.parse(text);
  key = all.keys?.[0] ?? all;
} catch {
  stop("what the Mac's Keychain holds is not JSON");
}
if (key.kty !== 'EC' || key.crv !== 'P-256' || !key.d || !key.kid) stop("what the Mac's Keychain holds is no private EC P-256 key");
process.stdout.write(JSON.stringify(key));
