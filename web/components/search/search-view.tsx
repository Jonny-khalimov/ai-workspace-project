"use client";

import { SearchX, Search as SearchIcon, TriangleAlert } from "lucide-react";
import { type FormEvent, useState } from "react";

import { DocumentTextSheet, type SheetDocument } from "@/components/documents/document-text-sheet";
import { ResultCard, ScoreRow } from "@/components/search/result-card";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { ApiError } from "@/lib/documents";
import { type SearchResponse, type SearchResult, searchDocuments } from "@/lib/search";
import { createClient } from "@/lib/supabase/client";

type Team = { id: string; name: string };
const ALL_TEAMS = "__all__";

async function getToken(): Promise<string> {
  const { data } = await createClient().auth.getSession();
  if (!data.session) throw new ApiError("Your session expired. Please log in again.", 401);
  return data.session.access_token;
}

type State =
  | { status: "idle" }
  | { status: "loading" }
  | { status: "error"; message: string }
  | { status: "ok"; data: SearchResponse };

export function SearchView({ teams }: { teams: Team[] }) {
  const [query, setQuery] = useState("");
  const [teamId, setTeamId] = useState(ALL_TEAMS);
  const [rewrite, setRewrite] = useState(true);
  const [rerank, setRerank] = useState(true);
  const [debug, setDebug] = useState(false);
  const [state, setState] = useState<State>({ status: "idle" });
  const [opened, setOpened] = useState<{ document: SheetDocument; chunkId: string } | null>(null);

  async function handleSubmit(event: FormEvent) {
    event.preventDefault();
    const q = query.trim();
    if (!q || state.status === "loading") return;
    setState({ status: "loading" });
    try {
      const data = await searchDocuments(await getToken(), {
        query: q,
        team_id: teamId === ALL_TEAMS ? undefined : teamId,
        rewrite: rewrite ? null : false, // on = automatic (skipped for specific queries)
        rerank,
        debug,
      });
      setState({ status: "ok", data });
    } catch (err) {
      setState({ status: "error", message: err instanceof Error ? err.message : "Search failed." });
    }
  }

  const openResult = (r: SearchResult) =>
    setOpened({ document: { id: r.document_id, title: r.document_title }, chunkId: r.chunk_id });

  return (
    <div className="flex flex-col gap-6">
      <form onSubmit={handleSubmit} className="flex flex-col gap-3" role="search">
        <div className="flex flex-col gap-2 sm:flex-row">
          <Input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="예: 연차는 며칠이에요?  ·  제12조  ·  출장비 정산 방법"
            aria-label="Search query"
            maxLength={500}
            className="h-10 flex-1"
            autoFocus
          />
          <Select
            items={{ [ALL_TEAMS]: "All my teams", ...Object.fromEntries(teams.map((t) => [t.id, t.name])) }}
            value={teamId}
            onValueChange={(value) => value && setTeamId(value)}
          >
            <SelectTrigger className="h-10 min-w-40" aria-label="Team">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value={ALL_TEAMS}>All my teams</SelectItem>
              {teams.map((t) => (
                <SelectItem key={t.id} value={t.id}>
                  {t.name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Button type="submit" className="h-10" disabled={!query.trim() || state.status === "loading"}>
            <SearchIcon />
            {state.status === "loading" ? "Searching…" : "Search"}
          </Button>
        </div>
        <div className="flex flex-wrap gap-x-5 gap-y-2 text-sm">
          <Toggle checked={rewrite} onChange={setRewrite} label="Rewrite query" hint="automatic: skipped for specific queries" />
          <Toggle checked={rerank} onChange={setRerank} label="Rerank (LLM)" />
          <Toggle checked={debug} onChange={setDebug} label="Debug" />
        </div>
      </form>

      {state.status === "error" && <p className="text-sm text-destructive">{state.message}</p>}
      {state.status === "ok" && <Results data={state.data} onOpen={openResult} />}

      <DocumentTextSheet
        document={opened?.document ?? null}
        focusChunkId={opened?.chunkId ?? null}
        getToken={getToken}
        onClose={() => setOpened(null)}
      />
    </div>
  );
}

function Toggle({ checked, onChange, label, hint }: { checked: boolean; onChange: (v: boolean) => void; label: string; hint?: string }) {
  return (
    <label className="flex cursor-pointer items-center gap-2" title={hint}>
      <input type="checkbox" className="size-4 accent-primary" checked={checked} onChange={(e) => onChange(e.target.checked)} />
      {label}
    </label>
  );
}

function Results({ data, onOpen }: { data: SearchResponse; onOpen: (r: SearchResult) => void }) {
  const [showAnyway, setShowAnyway] = useState(false);
  const debug = data.debug !== null;
  const hidden = !data.has_relevant_results && !showAnyway;

  return (
    <section className="flex flex-col gap-3" aria-live="polite">
      {data.warnings.map((w) => (
        <p key={w} className="flex gap-2 rounded-lg bg-amber-500/10 p-3 text-sm text-amber-700 dark:text-amber-400">
          <TriangleAlert className="size-4 shrink-0" />
          {w}
        </p>
      ))}

      {debug && <DebugPanel data={data} />}

      {data.results.length === 0 ? (
        <NotFound text="No passage matched your search." />
      ) : !data.has_relevant_results ? (
        <div className="flex flex-col gap-2">
          <NotFound text="문서에서 찾을 수 없습니다. No passage scored above the relevance threshold, so the documents probably do not answer this." />
          <button type="button" className="w-fit text-xs text-muted-foreground underline" onClick={() => setShowAnyway((v) => !v)}>
            {showAnyway ? "Hide" : "Show"} the closest passages anyway
          </button>
        </div>
      ) : (
        <p className="text-xs text-muted-foreground">
          {data.results.length} results{data.reranked ? ", ordered by LLM relevance" : ", ordered by fused rank (not reranked)"} ·{" "}
          {data.timings_ms.total} ms
        </p>
      )}

      {!hidden &&
        data.results.map((r, i) => (
          <div key={r.chunk_id} className={data.has_relevant_results ? undefined : "opacity-60"}>
            <ResultCard result={r} rank={i + 1} debug={debug} onOpen={onOpen} />
          </div>
        ))}
    </section>
  );
}

function NotFound({ text }: { text: string }) {
  return (
    <p className="flex items-center gap-2 rounded-lg border border-dashed p-4 text-sm">
      <SearchX className="size-4 shrink-0 text-muted-foreground" />
      {text}
    </p>
  );
}

const STAGES = ["rewrite", "keyword", "embed", "vector", "fusion", "rerank"] as const;

function DebugPanel({ data }: { data: SearchResponse }) {
  const d = data.debug!;
  const max = Math.max(1, ...STAGES.map((s) => data.timings_ms[s] ?? 0));
  const rows: [string, string][] = [
    ["Standalone query", data.standalone_query],
    ["Rewrite", data.rewrite_status + (d.rewrite_error ? ` (${d.rewrite_error})` : "")],
    ["Keywords", data.keywords.join(", ") || "–"],
    ["Expanded terms", data.expanded_terms.join(", ") || "–"],
    ["Kiwi terms (tsquery)", d.keyword_terms.join(" | ") || "–"],
    ["Article refs", [...d.article_refs, d.addenda ? "부칙" : ""].filter(Boolean).join(", ") || "–"],
    ["Hits", `keyword ${d.keyword_hits} · vector ${d.vector_hits} · candidates ${d.candidates.length}`],
    ["Vector scan", d.vector_scan ?? "–"],
    [
      "Rerank prompt",
      d.rerank.sent
        ? `${d.rerank.sent} passages × ${d.rerank.snippet_chars} chars · ~${d.rerank.prompt_tokens} / ${d.rerank.budget_tokens} tokens` +
          (d.rerank.error ? ` · error: ${d.rerank.error}` : "")
        : "off",
    ],
    ["Models", `rewrite ${data.models.rewrite ?? "–"} · embedding ${data.models.embedding ?? "–"} · rerank ${data.models.rerank ?? "–"}`],
  ];

  return (
    <Card size="sm">
      <CardHeader>
        <CardTitle className="text-sm">Debug</CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-4 text-xs">
        <dl className="grid grid-cols-1 gap-x-4 gap-y-1 sm:grid-cols-[10rem_1fr]">
          {rows.map(([k, v]) => (
            <div key={k} className="contents">
              <dt className="text-muted-foreground">{k}</dt>
              <dd className="mb-1 break-words sm:mb-0">{v}</dd>
            </div>
          ))}
        </dl>

        <div className="flex flex-col gap-1">
          <p className="text-muted-foreground">Timings (total {data.timings_ms.total} ms; keyword and vector run in parallel)</p>
          {STAGES.filter((s) => data.timings_ms[s] != null).map((s) => (
            <div key={s} className="grid grid-cols-[4.5rem_1fr_4rem] items-center gap-2">
              <span>{s}</span>
              <span className="h-1.5 overflow-hidden rounded-full bg-muted" aria-hidden>
                <span className="block h-full rounded-full bg-primary/70" style={{ width: `${(data.timings_ms[s] / max) * 100}%` }} />
              </span>
              <span className="text-right tabular-nums">{data.timings_ms[s]} ms</span>
            </div>
          ))}
        </div>

        <details>
          <summary className="cursor-pointer text-muted-foreground">
            All {d.candidates.length} fused candidates (before reranking)
          </summary>
          <ol className="mt-2 flex flex-col gap-2">
            {d.candidates.map((c, i) => (
              <li key={c.chunk_id} className="flex flex-col gap-1 border-l-2 pl-2">
                <span>
                  {i + 1}. {c.document_title} › {c.heading_path.at(-1)}
                </span>
                <ScoreRow result={c} />
              </li>
            ))}
          </ol>
        </details>
      </CardContent>
    </Card>
  );
}
