#!/usr/bin/env python3
"""The audience check warns when a public post names the internal site, by its old or new address."""
import importlib.util
import tempfile
from pathlib import Path

HOOK = Path(__file__).resolve().parent.parent / ".claude/hooks/check-audience-fit.py"
spec = importlib.util.spec_from_file_location("audience_fit", HOOK)
fit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fit)

CASES = [("blog.internal.sudorev.com", True), ("blog.internal.earlbear.com", True), ("blog.sudorev.com", False)]
with tempfile.TemporaryDirectory() as folder:
    post = Path(folder) / "post.mdx"
    for host, warned in CASES:
        post.write_text(f"---\naudience: external\n---\nRead it at https://{host}/a-post.\n")
        assert bool(fit.check_post(post, Path(folder))) is warned, f"{host}: expected a warning: {warned}"
print(f"audience fit test OK: {len(CASES)} addresses")
