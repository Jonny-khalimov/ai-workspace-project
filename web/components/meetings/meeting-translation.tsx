"use client";

import { useEffect, useState } from "react";

import { ErrorState } from "@/components/error-state";
import { TranslationView } from "@/components/documents/translation-view";
import { type DocumentItem, getDocument, getDocumentText, type ParsedDocument } from "@/lib/documents";
import { useI18n } from "@/lib/i18n";
import { meetingError } from "@/lib/meetings";

/** Feature 2's document translation, applied to the minutes (the meeting's entry in the search index). */
export function MeetingTranslation({ documentId }: { documentId: string }) {
  const { t } = useI18n();
  const [state, setState] = useState<{ doc: DocumentItem; parsed: ParsedDocument } | string | null>(null);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let stale = false;
    Promise.all([getDocument(documentId), getDocumentText(documentId)]).then(
      ([doc, parsed]) => !stale && setState({ doc, parsed }),
      (err: unknown) => !stale && setState(meetingError(err, t)),
    );
    return () => {
      stale = true;
    };
  }, [documentId, t, attempt]);
  if (state === null) return <p className="text-sm text-muted-foreground">{t("common.loading")}</p>;
  if (typeof state === "string")
    return (
      <ErrorState
        compact
        message={state}
        onRetry={() => {
          setState(null);
          setAttempt((n) => n + 1);
        }}
      />
    );
  return <TranslationView documentId={documentId} title={state.doc.title} version={state.doc.updated_at} parsed={state.parsed} />;
}
