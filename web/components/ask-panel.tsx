"use client";

import { Loader2 } from "lucide-react";
import { type FormEvent, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { type Locale, useI18n } from "@/lib/i18n";
import { pick, type Text } from "@/lib/public-page";

type Citation = { id: string; label: Text; page?: number | null };
type Turn = { question: string; answer: string | null; citations: Citation[] };
type ChatTurn = { role: "user" | "assistant"; text: string };

/** A short chat about ONE report (lease or career). It lives in this component: nothing is stored anywhere. */
export function AskPanel({
  page,
  onAsk,
  errorText,
}: {
  page: "lease" | "career";
  onAsk: (question: string, locale: Locale, history: ChatTurn[]) => Promise<{ answer: string; citations: Citation[] }>;
  errorText: (err: unknown) => string;
}) {
  const { t, locale } = useI18n();
  const [turns, setTurns] = useState<Turn[]>([]);
  const [text, setText] = useState("");
  const [error, setError] = useState<string | null>(null);
  const busy = turns.at(-1)?.answer === null;

  async function ask(question: string) {
    if (busy || question.trim().length < 2) return;
    const history = turns
      .slice(-3)
      .flatMap((turn) => [
        { role: "user" as const, text: turn.question },
        { role: "assistant" as const, text: turn.answer ?? "" },
      ]);
    setError(null);
    setText("");
    setTurns([...turns, { question: question.trim(), answer: null, citations: [] }]);
    try {
      const { answer, citations } = await onAsk(question.trim(), locale, history);
      setTurns([...turns, { question: question.trim(), answer, citations }]);
    } catch (err) {
      setTurns(turns);
      setText(question);
      setError(errorText(err));
    }
  }

  const submit = (event: FormEvent) => {
    event.preventDefault();
    void ask(text);
  };

  return (
    <Card data-testid="ask-panel">
      <CardHeader>
        <CardTitle>{t(`${page}.ask.title`)}</CardTitle>
        <CardDescription>{t(`${page}.ask.hint`)}</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        {turns.length === 0 && (
          <div className="flex flex-wrap gap-2">
            {(["example1", "example2", "example3"] as const).map((key) => (
              <Button key={key} variant="outline" className="h-auto min-h-8 py-1.5 whitespace-normal" onClick={() => void ask(t(`${page}.ask.${key}`))}>
                {t(`${page}.ask.${key}`)}
              </Button>
            ))}
          </div>
        )}
        <div className="flex flex-col gap-4" aria-live="polite">
          {turns.map((turn, i) => (
            <div key={i} className="flex flex-col gap-2">
              <p className="w-fit max-w-[90%] self-end rounded-xl bg-primary px-3 py-2 break-words text-primary-foreground">{turn.question}</p>
              {turn.answer === null ? (
                <p className="flex items-center gap-2 text-muted-foreground">
                  <Loader2 className="size-4 animate-spin" /> {t("lease.ask.thinking")}
                </p>
              ) : (
                <div className="flex w-fit max-w-[90%] flex-col gap-2 rounded-xl bg-muted px-3 py-2" data-testid="ask-answer">
                  <p className="leading-relaxed break-words whitespace-pre-wrap">{turn.answer}</p>
                  {turn.citations.length > 0 && (
                    <div className="flex flex-wrap gap-1">
                      {turn.citations.map((c) => (
                        <Badge key={c.id} variant="outline" className="h-auto whitespace-normal" data-testid="ask-citation">
                          {pick(c.label, locale)}
                          {c.page ? ` · ${t("lease.report.page", { n: c.page })}` : ""}
                        </Badge>
                      ))}
                    </div>
                  )}
                </div>
              )}
            </div>
          ))}
        </div>
        {error && (
          <p className="text-destructive" role="alert">
            {error}
          </p>
        )}
        <form onSubmit={submit} className="flex gap-2">
          <Input className="h-10" value={text} maxLength={500} placeholder={t(`${page}.ask.placeholder`)} aria-label={t(`${page}.ask.title`)} onChange={(e) => setText(e.target.value)} data-testid="ask-input" />
          <Button type="submit" className="h-10" disabled={busy || text.trim().length < 2} data-testid="ask-send">
            {t("lease.ask.send")}
          </Button>
        </form>
      </CardContent>
    </Card>
  );
}
