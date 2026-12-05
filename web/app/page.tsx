import { ApiStatus } from "@/components/api-status";

export default function Home() {
  return (
    <main className="flex min-h-screen flex-col items-center justify-center gap-4 p-8 text-center">
      <h1 className="text-4xl font-bold">AI Workspace</h1>
      <p className="text-lg">Hello 👋</p>
      <ApiStatus />
    </main>
  );
}
