"use client";

import { CheckCircle2, CircleAlert, UploadCloud } from "lucide-react";
import { useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { Progress } from "@/components/ui/progress";
import { ALLOWED_TYPES, MAX_UPLOAD_MB } from "@/lib/documents";
import { cn } from "@/lib/utils";

export type UploadItem = {
  key: number;
  name: string;
  progress: number;
  error: string | null;
  done: boolean;
};

type Props = {
  uploads: UploadItem[];
  onFiles: (files: File[]) => void;
  onClear: () => void;
};

export function UploadDropzone({ uploads, onFiles, onClear }: Props) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [dragging, setDragging] = useState(false);

  function take(list: FileList | null) {
    const files = Array.from(list ?? []);
    if (files.length) onFiles(files);
  }

  return (
    <div className="flex flex-col gap-3">
      <button
        type="button"
        onClick={() => inputRef.current?.click()}
        onDragOver={(e) => {
          e.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={(e) => {
          e.preventDefault();
          setDragging(false);
          take(e.dataTransfer.files);
        }}
        className={cn(
          "flex flex-col items-center gap-2 rounded-xl border-2 border-dashed px-6 py-10 text-center transition-colors",
          dragging ? "border-primary bg-primary/5" : "border-border hover:bg-muted/50",
        )}
      >
        <UploadCloud className="size-8 text-muted-foreground" />
        <span className="font-medium">Drop files here or click to choose</span>
        <span className="text-sm text-muted-foreground">
          {ALLOWED_TYPES.map((t) => t.toUpperCase()).join(", ")} · up to {MAX_UPLOAD_MB} MB each · several at once
        </span>
      </button>
      <input
        ref={inputRef}
        type="file"
        multiple
        hidden
        accept={ALLOWED_TYPES.map((t) => `.${t}`).join(",")}
        onChange={(e) => {
          take(e.target.files);
          e.target.value = ""; // allow choosing the same file again
        }}
      />

      {uploads.length > 0 && (
        <ul className="flex flex-col gap-2 rounded-xl border p-3">
          {uploads.map((u) => (
            <li key={u.key} className="flex flex-col gap-1 text-sm">
              <div className="flex items-center gap-2">
                {u.error ? (
                  <CircleAlert className="size-4 shrink-0 text-destructive" />
                ) : u.done ? (
                  <CheckCircle2 className="size-4 shrink-0 text-emerald-600" />
                ) : null}
                <span className="truncate font-medium">{u.name}</span>
                {!u.error && !u.done && <span className="ml-auto text-muted-foreground">{u.progress}%</span>}
                {u.done && <span className="ml-auto text-muted-foreground">Uploaded · see status below</span>}
              </div>
              {u.error ? (
                <p className="pl-6 text-destructive">{u.error}</p>
              ) : (
                !u.done && <Progress value={u.progress} />
              )}
            </li>
          ))}
          <li className="flex justify-end">
            <Button variant="ghost" size="sm" onClick={onClear}>
              Clear
            </Button>
          </li>
        </ul>
      )}
    </div>
  );
}
