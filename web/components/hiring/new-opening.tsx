"use client";

import { useRouter } from "next/navigation";

import { OpeningForm } from "@/components/hiring/opening-form";
import { PageHeader } from "@/components/shell/page-header";
import { createOpening } from "@/lib/hiring";
import { useI18n } from "@/lib/i18n";
import { useWorkspace } from "@/lib/workspace";

export function NewOpening() {
  const { t } = useI18n();
  const { withTeam } = useWorkspace();
  const router = useRouter();
  return (
    <div className="mx-auto flex w-full max-w-4xl flex-col gap-5 p-4 sm:p-8">
      <PageHeader title={t("hiring.new")} subtitle={t("hiring.newHint")} />
      <OpeningForm
        submitLabel={t("hiring.form.create")}
        onSubmit={async (fields) => {
          const opening = await createOpening(fields);
          router.push(withTeam(`/workspace/hiring/${opening.id}`));
        }}
      />
    </div>
  );
}
