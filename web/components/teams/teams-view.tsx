"use client";

import { Check, Copy, Eye, Mail, Pencil, Plus, RotateCcw, Trash2, TriangleAlert, X } from "lucide-react";
import { useRouter } from "next/navigation";
import { type FormEvent, useCallback, useEffect, useState } from "react";
import { toast } from "sonner";

import { ErrorState } from "@/components/error-state";
import { PageHeader } from "@/components/shell/page-header";
import { GlossaryCard } from "@/components/teams/glossary-card";
import { InviteLinkCard } from "@/components/teams/invite-link-card";
import { RowsSkeleton } from "@/components/shell/skeletons";
import {
  AlertDialog,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Badge } from "@/components/ui/badge";
import { DeleteOrganizationDialog } from "@/components/privacy/delete-dialogs";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { ApiError, errorMessage } from "@/lib/api";
import { formatDateTime, type MessageKey, useI18n } from "@/lib/i18n";
import {
  type Member,
  type Role,
  type TeamItem,
  type WorkerKey,
  type WorkerKeyCreated,
  addMember,
  changeRole,
  createTeam,
  createWorkerKey,
  deleteTeam,
  listMembers,
  listTeams,
  listWorkerKeys,
  reissueWorkerKey,
  removeMember,
  renameTeam,
  revokeWorkerKey,
  setHiring,
} from "@/lib/teams";
import { useWorkspace } from "@/lib/workspace";

const TEAM_ERRORS = ["general_team_protected", "last_team", "team_has_documents", "team_has_meetings", "last_admin", "duplicate", "not_admin", "forbidden"];

type Data = { teams: TeamItem[]; members: Member[]; keys: WorkerKey[] };

async function fetchAll(): Promise<Data> {
  const [teams, members, keys] = await Promise.all([listTeams(), listMembers(), listWorkerKeys()]);
  return { teams, members, keys };
}

/**
 * Admin screen: teams, people, employee keys. The page only hides itself from members for
 * convenience; every rule is enforced again by the API and the database.
 */
export function TeamsView() {
  const { t } = useI18n();
  const { me } = useWorkspace();
  const router = useRouter();
  const [data, setData] = useState<Data | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);

  const load = useCallback(
    () =>
      fetchAll().then(
        (next) => {
          setData(next);
          setLoadError(null);
        },
        (err: unknown) => setLoadError(errorMessage(err, t("common.unknownError"))),
      ),
    [t],
  );

  useEffect(() => {
    if (me.role !== "admin") return;
    let stale = false;
    fetchAll().then(
      (next) => !stale && setData(next),
      (err: unknown) => !stale && setLoadError(errorMessage(err, t("common.unknownError"))),
    );
    return () => {
      stale = true;
    };
  }, [me.role, t]);

  /** Show the translated rule ("last admin" etc.) when the API sends a known code. */
  const failText = useCallback(
    (err: unknown) =>
      err instanceof ApiError && err.code && TEAM_ERRORS.includes(err.code)
        ? t(`teams.errors.${err.code}` as MessageKey)
        : errorMessage(err, t("common.unknownError")),
    [t],
  );

  /** Run a change, toast the result, reload; `shell` = the sidebar's team list changes too. */
  const act = useCallback(
    async (action: () => Promise<unknown>, done: string, shell = false): Promise<boolean> => {
      try {
        await action();
        toast.success(done);
        if (shell) router.refresh();
        return true;
      } catch (err) {
        toast.error(failText(err));
        return false;
      } finally {
        await load();
      }
    },
    [failText, load, router],
  );

  if (me.role !== "admin") {
    return (
      <div className="mx-auto w-full max-w-5xl p-4 sm:p-8">
        <p className="text-sm text-muted-foreground">{t("teams.adminOnly")}</p>
      </div>
    );
  }

  return (
    <div className="mx-auto flex w-full max-w-5xl flex-col gap-6 p-4 sm:p-8">
      <PageHeader title={t("teams.title")} subtitle={t("teams.subtitle")} />
      {loadError && <ErrorState message={loadError} onRetry={() => void load()} />}
      {!data && !loadError && <RowsSkeleton rows={6} />}
      {data && (
        <>
          <TeamsCard teams={data.teams} act={act} />
          <MembersCard members={data.members} teams={data.teams} myId={me.userId} act={act} />
          <InviteLinkCard />
          <EmployeeKeysCard keys={data.keys} teams={data.teams} act={act} reload={load} failText={failText} />
          <GlossaryCard />
          <DangerZone orgName={me.orgName} />
        </>
      )}
    </div>
  );
}

type Act = (action: () => Promise<unknown>, done: string, shell?: boolean) => Promise<boolean>;

// --- teams ---------------------------------------------------------------------------------

function TeamsCard({ teams, act }: { teams: TeamItem[]; act: Act }) {
  const { t } = useI18n();
  const [name, setName] = useState("");
  const [editing, setEditing] = useState<string | null>(null);
  const [editName, setEditName] = useState("");
  const [confirming, setConfirming] = useState<TeamItem | null>(null);

  async function onCreate(e: FormEvent) {
    e.preventDefault();
    if (!name.trim()) return;
    if (await act(() => createTeam(name.trim()), t("teams.created"), true)) setName("");
  }

  async function saveRename(team: TeamItem) {
    setEditing(null);
    const next = editName.trim();
    if (next && next !== team.name) await act(() => renameTeam(team.id, next), t("teams.renamed"), true);
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>{t("teams.list")}</CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        <form onSubmit={(e) => void onCreate(e)} className="flex gap-2">
          <Input
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder={t("teams.newTeam")}
            aria-label={t("teams.newTeam")}
            maxLength={50}
            className="max-w-xs"
          />
          <Button type="submit" disabled={!name.trim()}>
            <Plus />
            {t("teams.create")}
          </Button>
        </form>
        <ul className="divide-y rounded-lg border">
          {teams.map((team) => {
            const general = team.name === "General";
            return (
              <li key={team.id} className="flex items-center gap-2 px-3 py-2 text-sm">
                {editing === team.id ? (
                  <form
                    className="flex flex-1 gap-2"
                    onSubmit={(e) => {
                      e.preventDefault();
                      void saveRename(team);
                    }}
                  >
                    <Input
                      autoFocus
                      value={editName}
                      maxLength={50}
                      onChange={(e) => setEditName(e.target.value)}
                      onKeyDown={(e) => e.key === "Escape" && setEditing(null)}
                      aria-label={t("teams.name")}
                      className="h-8 max-w-xs"
                    />
                    <Button type="submit" size="icon-sm" variant="ghost" aria-label={t("common.save")}>
                      <Check />
                    </Button>
                    <Button type="button" size="icon-sm" variant="ghost" aria-label={t("common.cancel")} onClick={() => setEditing(null)}>
                      <X />
                    </Button>
                  </form>
                ) : (
                  <>
                    <span className="font-medium">{team.name}</span>
                    {general && <Badge variant="secondary">{t("teams.protected")}</Badge>}
                    <span className="text-muted-foreground">{t("teams.members", { n: team.member_count })}</span>
                    <div className="ml-auto flex gap-1">
                      <Button
                        size="icon-sm"
                        variant="ghost"
                        disabled={general}
                        aria-label={`${t("common.rename")}: ${team.name}`}
                        onClick={() => {
                          setEditing(team.id);
                          setEditName(team.name);
                        }}
                      >
                        <Pencil />
                      </Button>
                      <Button
                        size="icon-sm"
                        variant="ghost"
                        disabled={general || teams.length <= 1}
                        aria-label={`${t("common.delete")}: ${team.name}`}
                        onClick={() => setConfirming(team)}
                      >
                        <Trash2 />
                      </Button>
                    </div>
                  </>
                )}
              </li>
            );
          })}
        </ul>
      </CardContent>

      <AlertDialog open={confirming !== null} onOpenChange={(open) => !open && setConfirming(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{t("teams.deleteTitle", { name: confirming?.name ?? "" })}</AlertDialogTitle>
            <AlertDialogDescription>{t("teams.deleteBody")}</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>{t("common.cancel")}</AlertDialogCancel>
            <Button
              variant="destructive"
              onClick={() => {
                const team = confirming;
                setConfirming(null);
                if (team) void act(() => deleteTeam(team.id), t("teams.deleted"), true);
              }}
            >
              {t("common.delete")}
            </Button>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </Card>
  );
}

// --- members -------------------------------------------------------------------------------

function MembersCard({ members, teams, myId, act }: { members: Member[]; teams: TeamItem[]; myId: string; act: Act }) {
  const { t } = useI18n();
  const teamName = new Map(teams.map((team) => [team.id, team.name]));
  const roles: Record<Role, string> = { admin: t("user.role.admin"), member: t("user.role.member") };

  return (
    <Card>
      <CardHeader>
        <CardTitle>{t("teams.people")}</CardTitle>
      </CardHeader>
      <CardContent>
        <ul className="divide-y rounded-lg border">
          {members.map((m) => {
            const missing = teams.filter((team) => !m.team_ids.includes(team.id));
            const label = m.full_name || m.email || m.user_id;
            return (
              <li
                key={m.user_id}
                className="flex flex-col gap-2 px-3 py-3 text-sm sm:flex-row sm:items-center"
                data-testid="member-row"
                data-email={m.email ?? ""}
              >
                <div className="min-w-0 sm:w-56">
                  <p className="truncate font-medium">
                    {label}
                    {m.user_id === myId && <span className="ml-1 text-xs text-muted-foreground">({t("teams.you")})</span>}
                  </p>
                  {m.email && m.full_name && <p className="truncate text-xs text-muted-foreground">{m.email}</p>}
                </div>
                <Select
                  items={roles}
                  value={m.role}
                  onValueChange={(v) => v && v !== m.role && void act(() => changeRole(m.user_id, v as Role), t("teams.roleChanged"), m.user_id === myId)}
                >
                  <SelectTrigger size="sm" className="w-28" aria-label={`${t("teams.role")}: ${label}`}>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="admin">{roles.admin}</SelectItem>
                    <SelectItem value="member">{roles.member}</SelectItem>
                  </SelectContent>
                </Select>
                <label className="flex items-center gap-1.5 text-xs whitespace-nowrap" title={t("teams.hiringHint")}>
                  <Checkbox
                    checked={m.role === "admin" || m.can_hire}
                    disabled={m.role === "admin"}
                    onCheckedChange={(v) => void act(() => setHiring(m.user_id, v === true), t("teams.hiringChanged"))}
                    data-testid="member-hiring"
                  />
                  {t("teams.hiring")}
                </label>
                <div className="flex flex-1 flex-wrap items-center gap-1">
                  {m.team_ids.map((id) => (
                    <Badge key={id} variant="outline" className="gap-1 pr-0.5">
                      {teamName.get(id) ?? "?"}
                      <button
                        type="button"
                        className="rounded-sm p-0.5 hover:bg-muted"
                        aria-label={t("teams.removeFrom", { team: teamName.get(id) ?? "" })}
                        onClick={() => void act(() => removeMember(id, m.user_id), t("teams.removed"), m.user_id === myId)}
                      >
                        <X className="size-3" />
                      </button>
                    </Badge>
                  ))}
                  {missing.length > 0 && (
                    <DropdownMenu>
                      <DropdownMenuTrigger render={<Button size="xs" variant="ghost" />}>
                        <Plus />
                        {t("teams.addToTeam")}
                      </DropdownMenuTrigger>
                      <DropdownMenuContent align="start">
                        {missing.map((team) => (
                          <DropdownMenuItem
                            key={team.id}
                            onClick={() => void act(() => addMember(team.id, m.user_id), t("teams.added"), m.user_id === myId)}
                          >
                            {team.name}
                          </DropdownMenuItem>
                        ))}
                      </DropdownMenuContent>
                    </DropdownMenu>
                  )}
                </div>
              </li>
            );
          })}
        </ul>
      </CardContent>
    </Card>
  );
}

// --- employee keys -------------------------------------------------------------------------

/**
 * Add a member: the server makes a key bound to that email and EMAILS it there. The admin sees the
 * delivery status, not the key. "Resend" makes a new key (the old one stops working). Only when the
 * email failed can the admin reveal the key, once, to pass it on by hand.
 */
function EmployeeKeysCard({
  keys,
  teams,
  act,
  reload,
  failText,
}: {
  keys: WorkerKey[];
  teams: TeamItem[];
  act: Act;
  reload: () => Promise<void>;
  failText: (err: unknown) => string;
}) {
  const { t, locale } = useI18n();
  const [fullName, setFullName] = useState("");
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<Role>("member");
  const general = teams.find((team) => team.name === "General");
  const [picked, setPicked] = useState<Set<string>>(() => new Set(general ? [general.id] : []));
  const [creating, setCreating] = useState(false);
  const [undelivered, setUndelivered] = useState<WorkerKeyCreated | null>(null); // the email failed
  const [revealed, setRevealed] = useState(false);
  const roles: Record<Role, string> = { admin: t("user.role.admin"), member: t("user.role.member") };
  const teamIds = [...picked].filter((id) => teams.some((team) => team.id === id));
  // Hide the panel once that key is revoked or replaced (it would show a dead key).
  const shown = undelivered && keys.find((k) => k.id === undelivered.key.id)?.status === "unused" ? undelivered : null;

  async function copy(text: string) {
    try {
      await navigator.clipboard.writeText(text);
      toast.success(t("teams.copied"));
    } catch {
      toast.error(t("common.unknownError"));
    }
  }

  async function issue(action: () => Promise<WorkerKeyCreated>): Promise<boolean> {
    setCreating(true);
    try {
      const created = await action();
      setRevealed(false);
      setUndelivered(created.secret ? created : null);
      if (created.secret) toast.error(t("teams.emailFailedToast"));
      else toast.success(t("teams.keyEmailed", { email: created.key.email }));
      await reload();
      return true;
    } catch (err) {
      toast.error(failText(err));
      return false;
    } finally {
      setCreating(false);
    }
  }

  async function onCreate(e: FormEvent) {
    e.preventDefault();
    if (teamIds.length === 0) {
      toast.error(t("teams.pickTeam"));
      return;
    }
    const ok = await issue(() =>
      createWorkerKey({ full_name: fullName.trim(), email: email.trim(), role, team_ids: teamIds }),
    );
    if (ok) {
      setFullName("");
      setEmail("");
    }
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>{t("teams.keys")}</CardTitle>
        <CardDescription>{t("teams.keysHint")}</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        <form onSubmit={(e) => void onCreate(e)} className="flex flex-col gap-3 rounded-lg border p-3">
          <div className="grid gap-3 sm:grid-cols-2">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="key_full_name">{t("teams.keyFullName")}</Label>
              <Input id="key_full_name" required maxLength={100} value={fullName} onChange={(e) => setFullName(e.target.value)} />
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="key_email">{t("teams.keyEmail")}</Label>
              <Input
                id="key_email"
                type="email"
                required
                maxLength={254}
                autoComplete="off"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
              />
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <span className="text-muted-foreground">{t("teams.keyRole")}</span>
            <Select items={roles} value={role} onValueChange={(v) => v && setRole(v as Role)}>
              <SelectTrigger size="sm" className="w-28" aria-label={t("teams.keyRole")}>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="member">{roles.member}</SelectItem>
                <SelectItem value="admin">{roles.admin}</SelectItem>
              </SelectContent>
            </Select>
          </div>
          <fieldset className="flex flex-wrap items-center gap-x-4 gap-y-2 text-sm">
            <legend className="mb-1 text-muted-foreground">{t("teams.keyTeams")}</legend>
            {teams.map((team) => (
              <label key={team.id} className="flex cursor-pointer items-center gap-1.5">
                <Checkbox
                  checked={picked.has(team.id)}
                  onCheckedChange={(on) =>
                    setPicked((prev) => {
                      const next = new Set(prev);
                      if (on) next.add(team.id);
                      else next.delete(team.id);
                      return next;
                    })
                  }
                />
                {team.name}
              </label>
            ))}
          </fieldset>
          <Button type="submit" className="w-fit" disabled={creating || teamIds.length === 0} data-testid="create-key">
            <Mail />
            {creating ? t("auth.wait") : t("teams.createKey")}
          </Button>
        </form>

        {shown?.secret && (
          <div className="flex flex-col gap-2 rounded-lg border border-destructive/40 bg-destructive/5 p-3" data-testid="undelivered-key">
            <p className="flex items-center gap-2 text-sm font-medium text-destructive">
              <TriangleAlert className="size-4 shrink-0" />
              {t("teams.emailFailedFor", { name: shown.key.full_name, email: shown.key.email })}
            </p>
            {shown.key.email_error_text && <p className="text-sm">{shown.key.email_error_text[locale]}</p>}
            <p className="text-xs text-muted-foreground">{t("teams.keyFallbackHint")}</p>
            {revealed ? (
              <div className="flex flex-wrap items-center gap-2">
                <code className="rounded-md bg-background px-3 py-2 font-mono text-lg tracking-widest" data-testid="worker-key-secret">
                  {shown.secret}
                </code>
                <Button variant="outline" onClick={() => void copy(shown.secret ?? "")}>
                  <Copy />
                  {t("teams.copyKey")}
                </Button>
              </div>
            ) : (
              <Button variant="outline" className="w-fit" onClick={() => setRevealed(true)} data-testid="show-key">
                <Eye />
                {t("teams.showKey")}
              </Button>
            )}
          </div>
        )}

        {keys.length === 0 ? (
          <p className="text-sm text-muted-foreground">{t("teams.noKeys")}</p>
        ) : (
          <ul className="divide-y rounded-lg border">
            {keys.map((k) => (
              <li
                key={k.id}
                className="flex flex-col gap-1 px-3 py-2 text-sm sm:flex-row sm:flex-wrap sm:items-center sm:gap-2"
                data-testid="worker-key-row"
                data-status={k.status}
                data-email={k.email}
              >
                <div className="flex flex-wrap items-center gap-2">
                  <Badge variant={k.status === "unused" ? "default" : "secondary"}>{t(`teams.keyStatus.${k.status}`)}</Badge>
                  <span className="font-medium">{k.full_name}</span>
                  <span className="text-muted-foreground">{k.email}</span>
                  {k.status === "unused" && k.email_status && (
                    <Badge variant={k.email_status === "failed" ? "destructive" : "outline"} data-testid="key-email-status">
                      {t(`teams.emailStatus.${k.email_status}`)}
                    </Badge>
                  )}
                </div>
                <span className="text-xs text-muted-foreground">
                  {roles[k.role]} · {k.team_names.join(", ")} ·{" "}
                  {k.status === "used" && k.used_at
                    ? t("teams.usedBy", { name: k.used_by_name ?? k.email, date: formatDateTime(k.used_at, locale) })
                    : t("teams.expires", { date: formatDateTime(k.expires_at, locale) })}
                  {k.created_by_name && ` · ${t("teams.createdBy", { name: k.created_by_name })}`}
                  {k.status === "unused" && k.email_error_text && (
                    <span className="text-destructive"> · {k.email_error_text[locale]}</span>
                  )}
                </span>
                <div className="flex gap-1 sm:ml-auto">
                  {k.status === "unused" && (
                    <Button size="sm" variant="ghost" onClick={() => void act(() => revokeWorkerKey(k.id), t("teams.revoked"))}>
                      <X />
                      {t("teams.revoke")}
                    </Button>
                  )}
                  {k.status !== "used" && (
                    <Button
                      size="sm"
                      variant="ghost"
                      disabled={creating}
                      onClick={() => void issue(() => reissueWorkerKey(k.id))}
                    >
                      <RotateCcw />
                      {t("teams.reissue")}
                    </Button>
                  )}
                </div>
              </li>
            ))}
          </ul>
        )}
      </CardContent>
    </Card>
  );
}

/** Step 11: delete the whole organization (PIPA). Two confirmations in the dialog. */
function DangerZone({ orgName }: { orgName: string }) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  return (
    <section className="flex flex-col gap-3 rounded-xl border border-destructive/40 p-4">
      <h2 className="font-semibold text-destructive">{t("privacy.dangerZone")}</h2>
      <p className="text-sm text-muted-foreground">{t("privacy.deleteOrgHint")}</p>
      <div>
        <Button variant="destructive" size="sm" onClick={() => setOpen(true)}>
          {t("privacy.deleteOrg")}
        </Button>
      </div>
      <DeleteOrganizationDialog open={open} onOpenChange={setOpen} orgName={orgName} />
    </section>
  );
}
