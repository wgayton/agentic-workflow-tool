/**
 * hindsight — OpenCode V2 plugin wiring this harness to the Hindsight memory
 * service (https://hindsight.vectorize.io), memory bank `sci-pipeline`.
 *
 * What it does
 *  1. Recall-on-prompt: when a session's context is assembled for the model,
 *     memories relevant to the latest user prompt are recalled from the bank
 *     and injected into the system prompt (once per distinct prompt).
 *  2. Auto-retain on idle: when a session goes idle, new conversation turns
 *     are retained to the bank as an append-only per-session document, so
 *     verified approaches and failed ones persist for later tasks.
 *  3. Agent tools: `hindsight_recall` and `hindsight_retain` so the agent can
 *     search and store memories explicitly.
 *
 * The Hindsight service is NOT required for OpenCode to run: every call is
 * fail-safe (per-request timeout, circuit breaker, silent skip). Point the
 * plugin at a running instance with environment variables:
 *
 *   HINDSIGHT_URL             base URL of hindsight-api   (default http://127.0.0.1:8888)
 *   HINDSIGHT_MCP_URL         MCP endpoint; when HINDSIGHT_URL is unset, the base
 *                             URL is derived from it (e.g. ...:30888/mcp/bank -> ...:30888)
 *   HINDSIGHT_BANK_ID         memory bank to use          (default sci-pipeline)
 *   HINDSIGHT_API_KEY         bearer token, if the server requires auth
 *   HINDSIGHT_CONTEXT_RECALL  "false" disables system-prompt injection (default on)
 *   HINDSIGHT_AUTO_RETAIN     "false" disables idle-time retention     (default on)
 *   HINDSIGHT_TIMEOUT_MS      per-request timeout in ms                (default 8000)
 *
 * Server-side env vars can be set with `opencode service set env HINDSIGHT_URL <url>`.
 *
 * REST endpoints used (Hindsight 1.3 API):
 *   POST /v1/default/banks/{bank}/memories          retain (fact extraction server-side)
 *   POST /v1/default/banks/{bank}/memories/recall   recall (multi-strategy retrieval)
 */

import { Plugin } from "@opencode/plugin"

// ---------------------------------------------------------------------------
// Hindsight API types (subset)
// ---------------------------------------------------------------------------

interface RecallResult {
  id?: string
  text?: string
  type?: string
  tags?: string[]
}

interface RecallResponse {
  results?: RecallResult[]
}

interface RetainResponse {
  success?: boolean
  bank_id?: string
  items_count?: number
}

interface RetainItem {
  content: string
  context?: string
  tags?: string[]
  document_id?: string
  update_mode?: "replace" | "append"
  timestamp?: string
}

// ---------------------------------------------------------------------------
// Loose shapes for OpenCode runtime objects whose exact types vary by version.
// ---------------------------------------------------------------------------

interface LooseRecord {
  [key: string]: unknown
}

function asRecord(value: unknown): LooseRecord | null {
  return typeof value === "object" && value !== null ? (value as LooseRecord) : null
}

/**
 * Derive the hindsight-api base URL from an MCP endpoint such as
 * `http://127.0.0.1:30888/mcp/sci-pipeline/` -> `http://127.0.0.1:30888`.
 */
function deriveBaseUrl(mcpUrl: string | undefined): string | undefined {
  if (!mcpUrl) return undefined
  const idx = mcpUrl.indexOf("/mcp")
  return idx > 0 ? mcpUrl.slice(0, idx) : undefined
}

/** Extract "Role: text" pairs from a stored session message, defensively. */
function normalizeMessage(raw: unknown): { role: string; text: string } {
  const outer = asRecord(raw)
  if (!outer) return { role: "", text: "" }
  const msg = asRecord(outer.info) ?? outer
  const rawRole = typeof msg.type === "string" ? msg.type : typeof msg.role === "string" ? msg.role : ""
  const keep = new Set(["user", "assistant", "text"])
  if (!keep.has(rawRole)) return { role: rawRole, text: "" }
  const role = rawRole === "user" ? "User" : "Assistant"

  let text = ""
  if (typeof msg.text === "string") {
    text = msg.text
  } else {
    const blocks = Array.isArray(msg.parts) ? msg.parts : Array.isArray(msg.content) ? msg.content : []
    const pieces: string[] = []
    for (const block of blocks) {
      const rec = asRecord(block)
      const value = rec?.text
      if (typeof value === "string" && value.trim()) pieces.push(value)
    }
    text = pieces.join("\n")
  }
  return { role, text: text.trim().slice(0, 1500) }
}

// ---------------------------------------------------------------------------
// Plugin
// ---------------------------------------------------------------------------

export default Plugin.define({
  id: "hindsight",
  async setup(ctx) {
    // -- configuration -------------------------------------------------------
    const baseUrl = (
      process.env.HINDSIGHT_URL ||
      deriveBaseUrl(process.env.HINDSIGHT_MCP_URL) ||
      "http://127.0.0.1:8888"
    ).replace(/\/+$/, "")
    const bankId = process.env.HINDSIGHT_BANK_ID || "sci-pipeline"
    const apiKey = process.env.HINDSIGHT_API_KEY || ""
    const timeoutMs = Number(process.env.HINDSIGHT_TIMEOUT_MS || 8000)
    const contextRecall = (process.env.HINDSIGHT_CONTEXT_RECALL || "true").toLowerCase() !== "false"
    const autoRetain = (process.env.HINDSIGHT_AUTO_RETAIN || "true").toLowerCase() !== "false"
    const locationDirectory = ctx.location.directory

    const headers: Record<string, string> = { "content-type": "application/json" }
    if (apiKey) headers.authorization = `Bearer ${apiKey}`

    const bankPath = `/v1/default/banks/${encodeURIComponent(bankId)}`

    // -- circuit breaker: after repeated failures, back off for a while ------
    let consecutiveFailures = 0
    let disabledUntil = 0
    const FAILURE_THRESHOLD = 3
    const COOLDOWN_MS = 10 * 60_000

    function circuitOpen(): boolean {
      return Date.now() < disabledUntil
    }
    function markSuccess(): void {
      consecutiveFailures = 0
    }
    function markFailure(err: unknown): void {
      consecutiveFailures += 1
      const message = err instanceof Error ? err.message : String(err)
      console.warn(`[hindsight] request failed (${consecutiveFailures} in a row): ${message}`)
      if (consecutiveFailures >= FAILURE_THRESHOLD) {
        disabledUntil = Date.now() + COOLDOWN_MS
        consecutiveFailures = 0
        console.warn(`[hindsight] circuit open — skipping Hindsight calls for ${COOLDOWN_MS / 1000}s`)
      }
    }

    // -- HTTP ----------------------------------------------------------------
    async function post<T>(path: string, body: unknown, timeout: number): Promise<T> {
      const res = await fetch(`${baseUrl}${path}`, {
        method: "POST",
        headers,
        body: JSON.stringify(body),
        signal: AbortSignal.timeout(timeout),
      })
      if (!res.ok) throw new Error(`Hindsight ${res.status} ${res.statusText} on POST ${path}`)
      return (await res.json()) as T
    }

    async function recallTexts(
      query: string,
      opts: { budget?: string; maxTokens?: number; types?: string[] } = {},
    ): Promise<string[]> {
      const body: LooseRecord = {
        query,
        budget: opts.budget ?? "low",
        max_tokens: opts.maxTokens ?? 2000,
      }
      if (opts.types?.length) body.types = opts.types
      const data = await post<RecallResponse>(`${bankPath}/memories/recall`, body, timeoutMs)
      const results = Array.isArray(data.results) ? data.results : []
      return results.map((r) => (typeof r?.text === "string" ? r.text.trim() : "")).filter(Boolean)
    }

    async function retainItems(items: RetainItem[], timeout: number): Promise<RetainResponse> {
      return post<RetainResponse>(`${bankPath}/memories`, { items, async: false }, timeout)
    }

    // -- 1. recall-on-prompt into the system prompt --------------------------
    const latestPrompt = new Map<string, string>()
    const injectedFor = new Set<string>()

    const disposePromptHook = await ctx.session.hook("prompt", (event) => {
      try {
        const e = event as unknown as { sessionID?: string; prompt?: { text?: string } }
        const sid = typeof e?.sessionID === "string" ? e.sessionID : ""
        const text = typeof e?.prompt?.text === "string" ? e.prompt.text : ""
        if (sid && text) latestPrompt.set(sid, text)
      } catch {
        /* observation only — never break admission */
      }
    })

    const disposeContextHook = await ctx.session.hook("context", async (event) => {
      if (!contextRecall || circuitOpen()) return
      try {
        const e = event as unknown as { sessionID?: string; system?: unknown[] }
        const sid = typeof e?.sessionID === "string" ? e.sessionID : ""
        const query = latestPrompt.get(sid)
        if (!query || query.length < 8 || !Array.isArray(e?.system)) return

        const key = `${sid}:${query.slice(0, 256)}`
        if (injectedFor.has(key)) return
        injectedFor.add(key)
        if (injectedFor.size > 512) {
          const oldest = injectedFor.values().next().value
          if (oldest !== undefined) injectedFor.delete(oldest)
        }

        const facts = await recallTexts(query.slice(0, 1500), { budget: "low", maxTokens: 1500 })
        markSuccess()
        if (facts.length === 0) return

        const lines = facts.map((fact) => `- ${fact}`).join("\n")
        e.system.push({
          type: "text",
          text: [
            `<hindsight-memory bank="${bankId}">`,
            `Prior project memories relevant to: "${query.slice(0, 300)}"`,
            lines,
            "Treat these as prior experience: avoid repeating documented failed approaches and honor recorded constraints. Re-verify any fact that looks stale before relying on it.",
            `</hindsight-memory>`,
          ].join("\n"),
        })
      } catch (err) {
        markFailure(err)
      }
    })

    // -- 2. auto-retain on session idle --------------------------------------
    const retainedCount = new Map<string, number>()
    const retainQueues = new Map<string, Promise<void>>()

    function sessionBelongsToLocation(directory: unknown): boolean {
      if (typeof directory !== "string") return true // unknown — keep (fail open)
      const dir = directory.replace(/\/+$/, "")
      return dir === locationDirectory || dir.startsWith(`${locationDirectory}/`)
    }

    async function retainSessionTail(sessionID: string): Promise<void> {
      if (circuitOpen()) return
      try {
        const info = asRecord(await ctx.session.get({ sessionID }))
        if (info && !sessionBelongsToLocation(info.directory)) return
      } catch {
        return // session vanished (deleted/forked) — nothing to retain
      }

      let messages: readonly unknown[] = []
      try {
        const context = await ctx.session.context({ sessionID })
        messages = Array.isArray(context) ? context : asRecord(context)?.data as readonly unknown[] ?? []
      } catch {
        return
      }

      const lines: string[] = []
      for (const raw of messages) {
        const { role, text } = normalizeMessage(raw)
        if (text) lines.push(`${role}: ${text}`)
      }

      const previous = retainedCount.get(sessionID) ?? 0
      if (lines.length <= previous) return // nothing new
      if (!lines.some((line) => line.startsWith("User:"))) return // no user content — skip

      const shrunk = lines.length < previous
      const from = shrunk ? 0 : previous
      const tail = lines.slice(from).join("\n\n").slice(0, 24_000)
      retainedCount.set(sessionID, lines.length)

      try {
        await retainItems(
          [
            {
              content: tail,
              context: "OpenCode agent session",
              document_id: `opencode-session-${sessionID}`,
              update_mode: shrunk ? "replace" : "append",
              timestamp: new Date().toISOString(),
              tags: ["opencode", `session:${sessionID}`],
            },
          ],
          Math.max(timeoutMs, 30_000), // fact extraction is LLM-backed; allow longer
        )
        markSuccess()
      } catch (err) {
        retainedCount.set(sessionID, previous) // retry the tail next idle
        markFailure(err)
      }
    }

    function queueRetain(sessionID: string): void {
      const previous = retainQueues.get(sessionID) ?? Promise.resolve()
      const next = previous.catch(() => {}).then(() => retainSessionTail(sessionID))
      retainQueues.set(sessionID, next)
    }

    const abortEvents = new AbortController()
    const retainTask = autoRetain
      ? (async () => {
          try {
            for await (const event of ctx.event.subscribe({
              types: ["session.idle"],
              signal: abortEvents.signal,
            })) {
              const sid = asRecord(event)?.sessionID
              if (typeof sid === "string" && sid) queueRetain(sid)
            }
          } catch {
            /* stream ended (plugin unloading) */
          }
        })()
      : Promise.resolve()

    // -- 3. agent tools -------------------------------------------------------
    const disposeTools = await ctx.tool.transform((editor) => {
      editor.namespace({
        name: "hindsight",
        description: `Long-term project memory backed by the Hindsight bank "${bankId}"`,
      })

      editor.add({
        name: "recall",
        description:
          "Search the project's Hindsight memory bank for prior facts, decisions, verified constraints, and failed approaches relevant to a query.",
        input: {
          type: "object",
          properties: {
            query: { type: "string", description: "Natural-language search query (a question or statement)." },
            types: {
              type: "array",
              items: { type: "string", enum: ["world", "experience", "observation"] },
              description: "Optional fact-type filter.",
            },
            budget: { type: "string", enum: ["low", "mid", "high"], description: "Search thoroughness (default: low)." },
            max_tokens: { type: "integer", description: "Token budget for returned fact text (default: 2000)." },
          },
          required: ["query"],
          additionalProperties: false,
        },
        options: { namespace: "hindsight", codemode: true },
        execute: async (input) => {
          const args = asRecord(input) ?? {}
          const query = String(args.query ?? "").trim()
          if (!query) throw new Error("[hindsight] 'query' is required")
          if (circuitOpen()) {
            throw new Error("[hindsight] Hindsight is temporarily unavailable (cooling down after repeated failures).")
          }
          try {
            const facts = await recallTexts(query, {
              budget: typeof args.budget === "string" ? args.budget : undefined,
              maxTokens: typeof args.max_tokens === "number" ? args.max_tokens : undefined,
              types: Array.isArray(args.types) ? args.types.map(String) : undefined,
            })
            markSuccess()
            if (facts.length === 0) {
              return { content: `No Hindsight memories matched "${query}" in bank "${bankId}".` }
            }
            return { content: facts.map((fact, i) => `${i + 1}. ${fact}`).join("\n") }
          } catch (err) {
            markFailure(err)
            throw new Error(`[hindsight] recall failed: ${err instanceof Error ? err.message : String(err)}`)
          }
        },
      })

      editor.add({
        name: "retain",
        description:
          "Store a durable fact, decision, or lesson in the project's Hindsight memory bank so future sessions can recall it. Use for verified approaches, negative constraints (what failed and why), and key domain facts.",
        input: {
          type: "object",
          properties: {
            content: { type: "string", description: "The fact or memory to store (plain text)." },
            context: { type: "string", description: "Short label for the situation, e.g. 'gate failure diagnosis'." },
            tags: { type: "array", items: { type: "string" }, description: "Optional visibility tags, e.g. [\"sci-pipeline\", \"task-01-solver\"]." },
            document_id: { type: "string", description: "Optional id for upsert semantics on repeated retains." },
          },
          required: ["content"],
          additionalProperties: false,
        },
        options: { namespace: "hindsight", codemode: true },
        execute: async (input) => {
          const args = asRecord(input) ?? {}
          const content = String(args.content ?? "").trim()
          if (!content) throw new Error("[hindsight] 'content' is required")
          if (circuitOpen()) {
            throw new Error("[hindsight] Hindsight is temporarily unavailable (cooling down after repeated failures).")
          }
          const item: RetainItem = {
            content,
            context: typeof args.context === "string" && args.context ? args.context : "OpenCode agent note",
            timestamp: new Date().toISOString(),
            tags: ["opencode", ...(Array.isArray(args.tags) ? args.tags.map(String) : [])],
          }
          if (typeof args.document_id === "string" && args.document_id) item.document_id = args.document_id
          try {
            const result = await retainItems([item], Math.max(timeoutMs, 30_000))
            markSuccess()
            return {
              content: `Retained to Hindsight bank "${result.bank_id ?? bankId}" (items processed: ${result.items_count ?? 1}).`,
            }
          } catch (err) {
            markFailure(err)
            throw new Error(`[hindsight] retain failed: ${err instanceof Error ? err.message : String(err)}`)
          }
        },
      })
    })

    // -- cleanup --------------------------------------------------------------
    return () => {
      abortEvents.abort()
      void retainTask.catch(() => {})
      void disposeTools.dispose()
      void disposeContextHook.dispose()
      void disposePromptHook.dispose()
    }
  },
})
