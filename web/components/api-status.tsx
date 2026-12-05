"use client";

import { useEffect, useState } from "react";

type HealthResponse = {
  status: string;
  service: string;
  environment: string;
  time: string;
};

type State =
  | { kind: "loading" }
  | { kind: "ok"; data: HealthResponse }
  | { kind: "error"; message: string };

const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export function ApiStatus() {
  const [state, setState] = useState<State>({ kind: "loading" });

  useEffect(() => {
    const controller = new AbortController();

    fetch(`${API_URL}/health`, { signal: controller.signal })
      .then(async (res) => {
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = (await res.json()) as HealthResponse;
        setState({ kind: "ok", data });
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted) return;
        const message = err instanceof Error ? err.message : "Unknown error";
        setState({ kind: "error", message });
      });

    return () => controller.abort();
  }, []);

  if (state.kind === "loading") {
    return <p className="text-zinc-500">Checking API…</p>;
  }

  if (state.kind === "error") {
    return (
      <p className="rounded-md bg-red-50 px-4 py-2 text-red-700">
        API not reachable at {API_URL} ({state.message})
      </p>
    );
  }

  return (
    <p className="rounded-md bg-green-50 px-4 py-2 text-green-700">
      API connected: {state.data.service} ({state.data.environment})
    </p>
  );
}
