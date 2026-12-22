"use client";

import { SearchX, Search as SearchIcon, TriangleAlert } from "lucide-react";
import { type FormEvent, useState } from "react";

import { ErrorState } from "@/components/error-state";
import { ResultCard, ScoreRow } from "@/components/search/result-card";
import { EmptyDocuments, useReadyCount } from "@/components/shell/empty-documents";
import { PageHeader } from "@/components/shell/page-header";
import { RowsSkeleton } from "@/components/shell/skeletons";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { errorMessage } from "@/lib/api";
import { useI18n } from "@/lib/i18n";
import { type SearchResponse, searchDocuments } from "@/lib/search";
import { useWorkspace } from "@/lib/workspace";

type State =
  | { status: "idle" }
  | { status: "loading" }
  | { status: "error"; message: string }
  | { status: "ok"; data: SearchResponse };

export function SearchView() {
  const { t } = useI18n();
  const { teamId } = useWorkspace();
  const readyCount = useReadyCount();
  const [query, setQuery] = useState("");
  const [rewrite, setRewrite] = useState(true);
  const [rerank, setRerank] = useState(true);
  const [debug, setDebug] = useState(false);
  const [state, setState] = useState<State>({ status: "idle" });

  function handleSubmit(event: FormEvent) {
    event.preventDefault();
    void search();
  }

  async function search() {
    const q = query.trim();
    if (!q || state.status === "loading") return;
    setState({ status: "loading" });
    try {
      const data = await searchDocuments({
        query: q,
        team_id: teamId ?? undefined,
        rewrite: rewrite ? null : false, // on = automatic (skipped for specific queries)
        rerank,
        debug,
      });
      setState({ status: "ok", data });
    } catch (err) {
      setState({ status: "error", message: errorMessage(err, t("common.unknownError")) });
    }
  }

  return (
    <div className="mx-auto flex w-full max-w-4xl flex-1 flex-col gap-6 p-4 sm:p-8">
      <PageHeader title={t("search.title")} subtitle={t("search.subtitle")} />
      {readyCount === 0 ? (
        <EmptyDocuments />
      ) : (
        <>
          <form onSubmit={handleSubmit} className="flex flex-col gap-3" role="search">
            <div className="flex flex-col gap-2 sm:flex-row">
              <Input
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder={t("search.placeholder")}
                aria-label={t("search.queryLabel")}
                maxLength={500}
                className="h-10 flex-1"
                autoFocus
              />
              <Button type="submit" className="h-10" disabled={!query.trim() || state.status === "loading"}>
                <SearchIcon />
                {state.status === "loading" ? t("search.searching") : t("search.submit")}
              </Button>
            </div>
            <div className="flex flex-wrap gap-x-5 gap-y-2 text-sm">
              <Toggle checked={rewrite} onChange={setRewrite} label={t("search.rewrite")} hint={t("search.rewriteHint")} />
              <Toggle checked={rerank} onChange={setRerank} label={t("search.rerank")} />
              <Toggle checked={debug} onChange={setDebug} label={t("search.debug")} />
            </div>
          </form>

          {state.status === "loading" && <RowsSkeleton rows={4} />}
          {state.status === "error" && <ErrorState compact message={state.message} onRetry={() => void search()} />}
          {state.status === "ok" && <Results data={state.data} />}
        </>
      )}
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

function Results({ data }: { data: SearchResponse }) {
  const { t } = useI18n();
  const [showAnyway, setShowAnyway] = useState(false);
  const debug = data.debug !== null;
  const hidden = !data.has_relevant_results && !showAnyway;

  return (
    <section className="flex flex-col gap-3" aria-live="polite">
      {data.warnings.map((w) => (
        <p key={w} className="flex gap-2 rounded-lg bg-warning-subtle p-3 text-sm text-warning-foreground">
          <TriangleAlert className="size-4 shrink-0" />
          {w}
        </p>
      ))}

      {debug && <DebugPanel data={data} />}

      {data.results.length === 0 ? (
        <NotFound text={t("search.noMatch")} />
      ) : !data.has_relevant_results ? (
        <div className="flex flex-col gap-2">
          <NotFound text={t("search.notRelevant")} />
          <button type="button" className="w-fit text-xs text-muted-foreground underline" onClick={() => setShowAnyway((v) => !v)}>
            {showAnyway ? t("search.hideAnyway") : t("search.showAnyway")}
          </button>
        </div>
      ) : (
        <p className="text-xs text-muted-foreground">
          {t("search.count", { n: data.results.length })} · {data.reranked ? t("search.orderedByLlm") : t("search.orderedByRank")} ·{" "}
          {data.timings_ms.total} ms
        </p>
      )}

      {!hidden &&
        data.results.map((r, i) => (
          <div key={r.chunk_id} className={data.has_relevant_results ? undefined : "opacity-60"}>
            <ResultCard result={r} rank={i + 1} debug={debug} />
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
