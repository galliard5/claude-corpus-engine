# Pinned build of the upstream MCP filesystem server (@modelcontextprotocol/server-filesystem).
#
# Replaces the Docker-published `mcp/filesystem:latest`, which lagged the npm source
# by ~7 releases (was built from source branch 2025.4.24 / published 2025-06-16).
# This pins the current release so upgrades are deliberate, not surprise `:latest` drift.
#
# Build (run from this directory):
#   docker build -t mcp/filesystem:2.6.0 .
#   docker tag mcp/filesystem:2.6.0 mcp/filesystem:latest
#
# Used by the "filesystem" MCP entry in claude_desktop_config.json as a per-session
# `docker run --rm` stdio server. Deliberately kept standalone (not in the corpus-mcp
# compose stack): ephemeral container isolation suits stateless, security-sensitive
# third-party file ops better than an always-on HTTP service would.
#
# To bump: change the pinned version below, rebuild with the matching tag, then
# RETAG THE LOCAL :latest at it and restart Claude Desktop:
#   docker build -t mcp/filesystem:<NEW> .
#   docker tag mcp/filesystem:<NEW> mcp/filesystem:latest
# Do NOT pin the tag in claude_desktop_config.json — Desktop rewrites that entry on
# restart and strips the image tag, so it always runs the untagged reference. The
# local :latest tag is what actually selects the build; a rebuild alone tags only
# the version and leaves Desktop on the old image.
#
# changed 2026-08-10: bumped 2026.1.14 -> 2026.7.10 (edit_file literal-$ corruption
#   fix #4225, security dep bump diff ^5->^8, read_media_file content-type fix,
#   openWorldHint:false on all 14 tools); corrected the stale bump instructions above.
# changed 2026-09-04: bumped 2026.7.10 -> 2026.8.31, the only release in between.
#   Dependency-led rather than feature-led: MCP SDK ^1.29 -> ^1.30 and glob ^10.5
#   -> ^13.0 (a two-major jump in the path matcher, the one thing here worth
#   watching). Upstream also moved to LF Projects, changing the package author and
#   license fields. Tool surface verified unchanged post-build via
#   check_schema_drift.py, which is the check that actually matters for the docs.
# changed 2026-09-26: local patch so tools/list declares JSON Schema 2020-12, not
#   draft-07 (built and tagged as 2026.8.31-schema2020).
# changed 2026-12-28: bumped 2026.8.31 -> 2.6.0. Upstream returned to semantic versions
#   at 1.0.0 (2026-10-11), so 2.6.0 is NEWER than every 2025.x/2026.x release even
#   though it sorts below them. Base image node:22 -> node:24 (2.0.0 requires >=24).
#   Dropped the 2026-09-26 patch: since 1.0.0 the server declares 2020-12 itself. The
#   SDK pull request that patch was waiting for was closed without merging.
#   Tool surface 14 -> 18: append_file, copy_file, delete_file, delete_directory; plus
#   directory_tree's optional depth. Also picks up the path-validation hardening in
#   2.0.1 and 2.4.2 and GHSA-rppc-7pwm-qf4p (fixed in 2.5.0).
#
# DELETES — do not add --allow-unconfirmed-delete to the ENTRYPOINT or to the client's
#   run arguments. Without it, delete_file and delete_directory ask the user to confirm
#   through the client, and refuse when the client cannot ask. That prompt is the only
#   thing between a model's tool call and a permanent delete on the live mount.
#
# BUILD PROBE — starts the server and reads tools/list, and fails the build if there is
#   no answer, if any schema declares draft-07, or if none declares 2020-12. Current MCP
#   clients reject every tool whose schema declares draft-07, so an image that regressed
#   would build cleanly and then serve nothing.

FROM node:24-alpine
RUN npm install -g @modelcontextprotocol/server-filesystem@2.6.0
RUN set -e; \
    printf '%s\n' \
      '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"build-probe","version":"0"}}}' \
      '{"jsonrpc":"2.0","method":"notifications/initialized"}' \
      '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' \
      | timeout 20 mcp-server-filesystem /tmp > /tmp/tools.json 2>/dev/null || true; \
    grep -q '"tools"' /tmp/tools.json || { echo "PROBE FAILED: no tools/list response"; exit 1; }; \
    if grep -q 'draft-07' /tmp/tools.json; then echo "PROBE FAILED: tools/list declares draft-07"; exit 1; fi; \
    grep -q 'draft/2020-12' /tmp/tools.json || { echo "PROBE FAILED: no schema declares 2020-12"; exit 1; }; \
    echo "PROBE OK: tools/list declares 2020-12"; rm /tmp/tools.json
ENTRYPOINT ["mcp-server-filesystem"]
