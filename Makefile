# EarlBear blog — common tasks
#
# Static Astro site with two audiences: the EXTERNAL site (blog.earlbear.com,
# GitHub Pages / gh-pages branch, public) and the INTERNAL site
# (blog.internal.earlbear.com, Cloudflare Pages, CF Access-gated). One repo, two
# builds selected by PUBLIC_AUDIENCE — see CLAUDE.md. Deploys are local; the only CI is the
# secret-scan and env-check GitHub checks (.github/workflows/).
# Design system is vendored. Run `make` with no args (or `make help`) for targets.

.DEFAULT_GOAL := help

.PHONY: help install install-hooks scan secret-scan-ci collect-secret encrypt decrypt key-backup key-restore key-status signing-key-status secrets-check dev dev-internal build build-internal preview deploy deploy-internal wire-comment-secrets audience-check sync-assets \
        regen-favicon tasks-check features-check features-seed posts-check diagrams-check visuals-check catalog-check expects-check repo-map-check site-address-check env-encrypted-test plugin-marker-test anchor-ids-check check \
        bench-diagram measure-layout layout-check reconcile-comments clean

help: ## List available targets
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) \
	  | awk 'BEGIN{FS=":.*?## "}{printf "  \033[36m%-16s\033[0m %s\n", $$1, $$2}'

## --- secrets -------------------------------------------------------------

install-hooks: ## Wire git hooks (secret scan + concurrent-change capture) — run once after clone
	@git config core.hooksPath .githooks
	@command -v gitleaks >/dev/null 2>&1 || echo "  warn: gitleaks not installed — brew install gitleaks"
	@sh scripts/setup-concurrency.sh
	@echo "  core.hooksPath -> .githooks (secret scan + concurrent-capture active)"

# No --verbose: --redact hides only each finding's own secret, and --verbose prints the whole line
# around it, so a second secret on that line would still show. Findings are listed from the report.
scan: ## Full gitleaks secret scan of the working tree + history
	@tmp=$$(mktemp -d) || exit 2; trap 'rm -rf "$$tmp"' EXIT; \
	 gitleaks detect --source . --redact --no-banner --report-format json --report-path "$$tmp/report.json"; rc=$$?; \
	 if [ -s "$$tmp/report.json" ] && command -v jq >/dev/null 2>&1; then \
	   jq -r '.[] | "  \(.File):\(.StartLine)  rule \(.RuleID)  commit \(.Commit[0:12])"' "$$tmp/report.json"; \
	 fi; \
	 exit $$rc

# The GitHub check (.github/workflows/secret-scan.yml) runs this target; scripts/secret-scan-ci.sh
# does the scan and says at its top what it scans and what it can't stop. BASE=all scans every
# commit. Only a BASE typed on the command line counts, so a BASE left in the shell's environment
# can't change what is scanned. It reaches the script unexpanded, as an environment value, never as
# make or shell text. (make passes every variable typed on the command line to each recipe's
# environment, expanding it on the way; unexport stops that for BASE.)
unexport BASE
secret-scan-ci: export SECRET_SCAN_BASE = $(if $(filter command line,$(origin BASE)),$(value BASE))
secret-scan-ci: ## Scan the commits after BASE for secrets, as the GitHub check does (BASE defaults to origin/main)
	@sh scripts/secret-scan-ci.sh "$$SECRET_SCAN_BASE"

# The internal deploy (`make deploy-internal`) auths wrangler with a scoped
# CLOUDFLARE_API_TOKEN (Account:Cloudflare Pages:Edit), stored dotenvx-ENCRYPTED in
# .env and injected via `dotenvx run --` — the auth model the earlbear-domain
# deploy-contract audit requires (not machine wrangler OAuth). The dotenvx PRIVATE
# key (.env.keys) is gitignored and lives only on this machine, so LastPass is its
# source-of-truth backup. Requires the lpass CLI + an active session (`lpass login
# <email>`).
#
# Set/rotate the token with the same codified flow as earlbear-domain:
#   make collect-secret VARS=CLOUDFLARE_API_TOKEN   # seeds a placeholder in .env, opens it
#   # paste the value, then:
#   make encrypt        # plaintext → dotenvx ciphertext (safe to commit)
#   make key-backup     # back the private key up to LastPass
collect-secret: ## Seed placeholder(s) for VARS=<name...> in .env (gitignored), open to paste, then `make encrypt`
	@test -n "$(VARS)" || { echo "Usage: make collect-secret VARS=\"CLOUDFLARE_API_TOKEN\""; exit 2; }
	@scripts/collect-secret.sh $(VARS)

encrypt: ## Encrypt .env in place (after pasting a secret — plaintext → dotenvx ciphertext)
	./node_modules/.bin/dotenvx encrypt
	@# Nudge: a new/changed secret means .env.keys may have changed (a first-ever encrypt
	@# creates it). LastPass is its only backup — lose it and every `encrypted:` value is
	@# unrecoverable. Advisory only (never blocks). Skip with EB_NO_BACKUP_NUDGE=1.
	@[ "$${EB_NO_BACKUP_NUDGE:-}" = "1" ] || sh scripts/key-backup-nudge.sh

decrypt: ## Decrypt .env locally (rarely needed; requires .env.keys)
	./node_modules/.bin/dotenvx decrypt
	@echo "  reminder: .env now holds PLAINTEXT — do NOT commit; run 'make encrypt' when done."

key-backup: ## Back up .env.keys (dotenvx private key) to LastPass (source of truth)
	@npm run --silent key-backup

key-restore: ## Restore .env.keys from LastPass (on a fresh clone / new machine)
	@npm run --silent key-restore

key-status: ## Show whether .env.keys is backed up in LastPass + present locally
	@npm run --silent key-status

SIGNING_KEY := ../earlbear-agentic-workflow/scripts/lib/signing-key.mjs
signing-key-status: ## Say where the shared staff sign-in key is found on this computer (never prints it)
	@node $(SIGNING_KEY) status

## --- develop -------------------------------------------------------------

install: ## Install dependencies (all public — no token needed)
	npm install

# Ensure node_modules is present + in sync with the lockfile before any build/deploy,
# so a fresh checkout deploy doesn't fail on a missing local wrangler/dotenvx. Runs
# `npm ci` only when package-lock.json is newer than node_modules (cheap no-op otherwise).
# The earlbear-domain deploy-contract audit requires build/deploy to have this prerequisite.
node_modules: package-lock.json
	npm ci
	@touch node_modules

dev: ## Run the local dev server for the EXTERNAL/public site (drafts visible) at localhost:4343
	@# Plain `astro dev` = the PUBLIC audience: no comment layer, no Supabase, no CF-Access-gated
	@# content — a preview of exactly what ships to blog.earlbear.com. This is intentional; for the
	@# INTERNAL site with the comment layer, use `make dev-internal`. Bare `astro dev` needs NO
	@# secrets (the external build reads none), so it does not go through dotenvx.
	npm run dev

# The blessed way to run the INTERNAL site locally (comment layer, Supabase-backed). TWO things
# the plain `astro dev` gets wrong and silently degrade with NO error until you hit the comment
# layer (learned the hard way — see docs/run-locally.md / the run-blog-locally skill):
#   1. PUBLIC_AUDIENCE=internal — else Astro compiles the internal audience OUT: the comment layer
#      is tree-shaken, `data-audience=external`, and pressing C does nothing (looks like a bug).
#   2. dotenvx run -- — else Astro reads .env as raw text and inlines the dotenvx CIPHERTEXT
#      (`PUBLIC_SUPABASE_URL="encrypted:…"`) verbatim → supabase-js throws
#      "Invalid supabaseUrl" at createClient and the layer never initializes. dotenvx DECRYPTS
#      .env first (needs .env.keys), so the real https:// URL + publishable key reach the build.
# Local token minting is handled by the DEV-ONLY dev-auth-token integration (identity defaults to
# dev@earlbear.com / EB_DEV_LOGIN_EMAIL), which needs the local signing key — see
# `make signing-key-status`. No key → the layer loads but reads nothing (the secure empty default).
dev-internal: ## Run the local dev server for the INTERNAL site WITH the comment layer (dotenvx-decrypted, PUBLIC_AUDIENCE=internal) at localhost:4343
	PUBLIC_AUDIENCE=internal ./node_modules/.bin/dotenvx run --quiet -- npx astro dev --port 4343

build: node_modules ## Production build to dist/ (external site: drafts + internal posts excluded)
	npm run build:external

build-internal: node_modules ## Production build to dist/ for the internal site (external posts excluded)
	npm run build:internal

preview: ## Serve the built dist/ locally
	npm run preview

audience-check: ## Verify the built dist/ contains no cross-audience content (fail-closed)
	npm run audience-check

## --- design system (vendored) --------------------------------------------

sync-assets: ## Re-pull tokens CSS + SVG assets from ../earlbear-design-system
	npm run sync-assets

regen-favicon: ## Rebuild public/favicon.svg from the Earl mark, tinted --color-accent
	npm run regen-favicon

## --- governance ----------------------------------------------------------

tasks-check: ## Verify docs/tasks/ invariant (done=closed, backlog=open)
	npm run tasks-check

features-check: ## Check docs/features/ why-docs for drift (auto-heals moves)
	npm run features:check

features-seed: ## Seed hashes for any uncached feature anchors
	npm run features:seed

posts-check: ## Validate blog-post frontmatter + voice rules
	npm run posts-check

diagrams-check: ## Verify every component used in an .mdx post is imported
	npm run diagrams-check

visuals-check: ## Nudge: flag wall-of-text sections with no visual (advisory)
	npm run visuals-check

catalog-check: ## Nudge: flag diagram components/shapes missing from the catalog (advisory)
	npm run catalog-check

expects-check: ## Nudge: flag a post whose frontmatter `expects` a visual it lacks (advisory)
	npm run expects-check

repo-map-check: ## Check the internal Repo Map (src/repo-map/artifact.html) data against the live earlbear-* ecosystem (drift → exit 1)
	@node .claude/skills/manage-repo-map/scripts/scan-repos.mjs

secrets-check: ## Fail if any tracked .env* holds a plaintext value (structural dotenvx guard)
	@python3 .claude/hooks/check-env-encrypted.py --check

anchor-ids-check: build-internal ## Fail if any commentable diagram element (node/edge/row) in the built dist/ lacks its stable anchor id
	@python3 .claude/hooks/check-anchor-ids.py --check dist

# By default the domain repo next door is required (EB_REQUIRE_SIBLINGS=1): a missing neighbour
# fails rather than skipping; pass EB_REQUIRE_SIBLINGS=0 to skip that side. domains.yaml is read
# from the neighbour's main branch, whatever that folder has checked out. To check a pair of
# rename PRs together, point at the domain PR's worktree and read its file on disk:
#   make site-address-check EB_DOMAIN_REPO=<domain worktree folder> EB_DOMAIN_REF=.
EB_REQUIRE_SIBLINGS ?= 1
site-address-check: ## Fail if the site addresses in public/CNAME, astro.config.mjs and the domain repo's domains.yaml disagree
	@EB_REQUIRE_SIBLINGS=$(EB_REQUIRE_SIBLINGS) python3 scripts/check-site-address.py

env-encrypted-test: ## The .env* plaintext check blocks plain values and refuses when git can't list files (quiet unless it fails)
	@out=$$(python3 scripts/check-env-encrypted.test.py 2>&1) || { echo "$$out"; exit 1; }

plugin-marker-test: ## The plugin-check hook in .claude/settings.json runs once, and skips under the new or the old marker name
	@bash scripts/test-plugin-check-marker.sh

check: tasks-check features-check posts-check diagrams-check visuals-check catalog-check expects-check secrets-check site-address-check env-encrypted-test plugin-marker-test anchor-ids-check layout-check ## Run all governance checks

## --- measure --------------------------------------------------------------

bench-diagram: ## A/B + perf harness for the use-case diagram → docs/diagram-bench.md
	npm run bench:diagram

# Builds, serves over HTTP, measures, tears the server down. The serving is part of
# the target ON PURPOSE: the one time this was measured by hand, it was measured from
# a file:// path, every number came back 0px, and a real mobile-overflow bug was closed
# as "could not reproduce" (see docs/tasks/done.md). Making the correct setup the
# default one-command path is most of the fix; scripts/measure-layout.mjs refuses an
# unstyled page for when someone drives it by hand anyway.
# `auto` = every page in dist/, not a hand-listed sample. The old default listed two
# pages, and a full sweep on 2026-08-06 found the INTERNAL build — 48 pages, 4x the
# external surface — had never been measured at all: 54 of its 96 measurements
# overflowed. A sample chosen by whoever is writing the fix tests the fix, not the site.
MEASURE_PATHS  ?= auto
MEASURE_WIDTHS ?= 320,375,480
# The overflow budget for the GATE. 0 because there is no such thing as a little bit of
# sideways scroll: the page either fits the phone or it does not.
MEASURE_BUDGET ?= 0

# $(1) = extra flags for the measuring script. Serving is part of the recipe ON PURPOSE
# (see above) — it is the setup that gets done wrong by hand.
define measure_served
	@npx astro preview --port 4343 >/dev/null 2>&1 & \
	 pid=$$!; \
	 for i in $$(seq 1 60); do curl -sf http://localhost:4343/ >/dev/null 2>&1 && break; sleep 0.5; done; \
	 node --experimental-websocket scripts/measure-layout.mjs http://localhost:4343 \
	   --paths '$(MEASURE_PATHS)' --widths '$(MEASURE_WIDTHS)' $(1); \
	 rc=$$?; kill $$pid 2>/dev/null; exit $$rc
endef

measure-layout: build ## Measure horizontal overflow of the BUILT site over HTTP — reports, does not fail (use layout-check to gate)
	$(call measure_served,)

# The gate. Both audiences, because they are different sites: only 2 of 35 posts build
# externally, so the external sweep covers 11 pages and the internal one 48. Measuring
# one and inferring the other is how the internal build went a year unmeasured.
layout-check: ## Fail if ANY page of EITHER build overflows horizontally at 320/375/480px
	@$(MAKE) --no-print-directory build >/dev/null
	@echo "  layout-check: external build"
	$(call measure_served,--max-overflow $(MEASURE_BUDGET))
	@$(MAKE) --no-print-directory build-internal >/dev/null
	@echo "  layout-check: internal build"
	$(call measure_served,--max-overflow $(MEASURE_BUDGET))

## --- comments -------------------------------------------------------------

# Range-anchored comments store their passage as text + context + a content-hash (Axis B4). When
# a post is EDITED, that hash drifts. reconcile-comments re-locates each range passage in the
# freshly-built post and emits the UPDATEs to re-anchor them — or FAILS LOUD (exit 1, full debug)
# on a passage that's genuinely gone. Run it on-demand after editing a post that has comments;
# it is NOT wired into build/deploy (keeps those fast + offline). See docs/comments-design.md B4.
#
# The DB read (fetch this post's range comments) + write-back (apply the UPDATEs) are done by the
# operator via the Supabase MCP / a service-role wrapper — this target runs the pure reconcile
# ENGINE over the built HTML + a comments JSON, so no service key touches this Makefile. Usage:
#   make build-internal                                   # produce dist/blog/<slug>/index.html
#   # fetch range comments for the post as JSON → comments.json (MCP select), then:
#   make reconcile-comments SLUG=<slug> COMMENTS=comments.json
#   # apply the printed `updates` as UPDATEs (MCP); orphans (exit 1) are reconciled by hand.
reconcile-comments: ## Re-anchor a post's range comments after an edit (fail-loud on a gone passage). SLUG=<slug> COMMENTS=<file.json>
	@test -n "$(SLUG)" || { echo "Usage: make reconcile-comments SLUG=<post-slug> COMMENTS=<file.json> [ALLOW_ORPHANS=1]"; exit 2; }
	@test -n "$(COMMENTS)" || { echo "Usage: make reconcile-comments SLUG=<post-slug> COMMENTS=<file.json> [ALLOW_ORPHANS=1]"; exit 2; }
	node scripts/reconcile-comments.mjs --slug "$(SLUG)" --comments "$(COMMENTS)" \
	  $(if $(POST_COMMIT),--post-commit "$(POST_COMMIT)",) $(if $(ALLOW_ORPHANS),--allow-orphans,)

## --- ship ----------------------------------------------------------------

deploy: node_modules ## Build + guard + push dist/ to gh-pages — publishes the EXTERNAL site (blog.earlbear.com)
	npm run deploy

# The scoped Account:Pages:Edit token can't read /memberships, so wrangler must NOT resolve the
# account itself — pass CLOUDFLARE_ACCOUNT_ID explicitly. Non-secret; owned by earlbear-domain
# (the single source for sibling repos). Mirrors earlbear-gtm-workflow's Makefile.
CF_ACCOUNT_ID ?= $(shell make -C ../earlbear-domain -s account-id 2>/dev/null)

deploy-internal: node_modules ## Build + guard + deploy to Cloudflare Pages — publishes the INTERNAL site (blog.internal.earlbear.com)
	@# Two fixes so `make deploy-internal` works standalone (was requiring both to be exported by hand):
	@#  1. PUBLIC_AUDIENCE=internal — the deploy:internal script's `check-audience --assert-target internal`
	@#     runs BEFORE build:internal sets it inline, so it must be in the env up front.
	@#  2. CLOUDFLARE_ACCOUNT_ID — see the note above (scoped token can't read /memberships).
	@test -n "$(CF_ACCOUNT_ID)" || (echo "FAIL: no CLOUDFLARE_ACCOUNT_ID (is ../earlbear-domain present?)" && exit 1)
	PUBLIC_AUDIENCE=internal CLOUDFLARE_ACCOUNT_ID=$(CF_ACCOUNT_ID) npm run deploy:internal

# The comment-layer token-exchange Function needs three CF Pages secrets on earlbear-blog-internal.
# These live in the Pages secret store (NOT dotenvx .env — they're the Function's server-side runtime
# env), mirroring gtm's pattern (../earlbear-agentic-workflow .env.example + import-signing-key.sh).
# Every value is piped via stdin from a file / the domain repo — NEVER passed on argv or printed.
#   SUPABASE_SIGNING_KEY  — the EC P-256 private JWK (gtm's helper reads it from the Mac's Keychain)
#   CF_ACCESS_TEAM_DOMAIN — earlbear.cloudflareaccess.com (the org constant)
#   CF_ACCESS_AUDIENCE    — the internal-blog Access app's OWN aud tag, read live from earlbear-domain
CF_INTERNAL_PROJECT := earlbear-blog-internal
CF_ACCESS_TEAM_DOMAIN := earlbear.cloudflareaccess.com
wire-comment-secrets: node_modules ## Set the 3 CF Pages secrets the comment Function needs (values piped via stdin, never printed)
	@test -n "$(CF_ACCOUNT_ID)" || { echo "FAIL: no CLOUDFLARE_ACCOUNT_ID (is ../earlbear-domain present?)"; exit 1; }
	@env -u SUPABASE_SIGNING_KEY $(MAKE) -s signing-key-status
	@echo "→ SUPABASE_SIGNING_KEY (piping the private JWK from where signing-key-status found it)"
	@# Read the key first, then pipe it: wrangler uploads an EMPTY secret when nothing is piped in. This goes live, so a
	@# key set in this shell (a test's, an old one) is not looked at, and anything but a private EC P-256 key stops here.
	@key=$$(env -u SUPABASE_SIGNING_KEY node --input-type=module -e 'import { signingKeyText } from "$(abspath $(SIGNING_KEY))"; const text = signingKeyText(process.cwd()) || "{}", all = JSON.parse(text), k = all.keys?.[0] ?? all; if (k.kty === "EC" && k.crv === "P-256" && k.d && k.kid) process.stdout.write(text)') && test -n "$$key" \
	  || { echo "FAIL: could not read the shared signing key — see make signing-key-status"; exit 1; }; \
	  printf '%s' "$$key" | CLOUDFLARE_ACCOUNT_ID=$(CF_ACCOUNT_ID) ./node_modules/.bin/dotenvx run --quiet -- \
	    ./node_modules/.bin/wrangler pages secret put SUPABASE_SIGNING_KEY --project-name $(CF_INTERNAL_PROJECT)
	@echo "→ CF_ACCESS_TEAM_DOMAIN ($(CF_ACCESS_TEAM_DOMAIN))"
	@printf '%s' "$(CF_ACCESS_TEAM_DOMAIN)" | CLOUDFLARE_ACCOUNT_ID=$(CF_ACCOUNT_ID) ./node_modules/.bin/dotenvx run --quiet -- \
	  ./node_modules/.bin/wrangler pages secret put CF_ACCESS_TEAM_DOMAIN --project-name $(CF_INTERNAL_PROJECT)
	@echo "→ CF_ACCESS_AUDIENCE (reading the internal-blog Access app aud from ../earlbear-domain, piped via stdin)"
	@aud=$$(make -C ../earlbear-domain -s blog-internal-aud 2>/dev/null); \
	  test -n "$$aud" || { echo "FAIL: could not read the blog Access app aud from ../earlbear-domain (need: make -C ../earlbear-domain blog-internal-aud)"; exit 1; }; \
	  printf '%s' "$$aud" | CLOUDFLARE_ACCOUNT_ID=$(CF_ACCOUNT_ID) ./node_modules/.bin/dotenvx run --quiet -- \
	    ./node_modules/.bin/wrangler pages secret put CF_ACCESS_AUDIENCE --project-name $(CF_INTERNAL_PROJECT)
	@echo "✓ all 3 comment-layer secrets set on $(CF_INTERNAL_PROJECT). Now: make deploy-internal"

## --- housekeeping --------------------------------------------------------

clean: ## Remove build output and Astro cache
	rm -rf dist .astro
