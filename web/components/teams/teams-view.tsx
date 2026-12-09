"use client";

import { Check, Copy, Link2, Pencil, Plus, Trash2, X } from "lucide-react";
import { useRouter } from "next/navigation";
import { type FormEvent, useCallback, useEffect, useState } from "react";
import { toast } from "sonner";

import { PageHeader } from "@/components/shell/page-header";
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
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { ApiError, errorMessage } from "@/lib/api";
import { formatDateTime, type MessageKey, useI18n } from "@/lib/i18n";
import {
  type Invite,
  type Member,
  type Role,
  type TeamItem,
  addMember,
  changeRole,
  createInvite,
  createTeam,
  deleteTeam,
  listInvites,
  listMembers,
  listTeams,
  removeMember,
  renameTeam,
  revokeInvite,
} from "@/lib/teams";
import { useWorkspace } from "@/lib/workspace";

const TEAM_ERRORS = ["general_team_protected", "last_team", "team_has_documents", "last_admin", "duplicate", "not_admin", "forbidden"];

type Data = { teams: TeamItem[]; members: Member[]; invites: Invite[] };

async function fetchAll(): Promise<Data> {
  const [teams, members, invites] = await Promise.all([listTeams(), listMembers(), listInvites()]);
  return { teams, members, invites };
}

/**
 * Admin screen: teams, people, invite links. The page only hides itself from members for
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
      {loadError && <p className="text-sm text-destructive">{loadError}</p>}
      {!data && !loadError && <RowsSkeleton rows={6} />}
      {data && (
        <>
          <TeamsCard teams={data.teams} act={act} />
          <MembersCard members={data.members} teams={data.teams} myId={me.userId} act={act} />
          <InvitesCard invites={data.invites} teams={data.teams} act={act} reload={load} failText={failText} />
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
              <li key={m.user_id} className="flex flex-col gap-2 px-3 py-3 text-sm sm:flex-row sm:items-center">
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

// --- invites -------------------------------------------------------------------------------

function InvitesCard({
  invites,
  teams,
  act,
  reload,
  failText,
}: {
  invites: Invite[];
  teams: TeamItem[];
  act: Act;
  reload: () => Promise<void>;
  failText: (err: unknown) => string;
}) {
  const { t, locale } = useI18n();
  const [role, setRole] = useState<Role>("member");
  const general = teams.find((team) => team.name === "General");
  const [picked, setPicked] = useState<Set<string>>(() => new Set(general ? [general.id] : []));
  const [creating, setCreating] = useState(false);
  const [fresh, setFresh] = useState<string | null>(null); // the link is shown once (only its hash is stored)
  const roles: Record<Role, string> = { admin: t("user.role.admin"), member: t("user.role.member") };
  const teamIds = [...picked].filter((id) => teams.some((team) => team.id === id));

  async function copy(url: string) {
    try {
      await navigator.clipboard.writeText(url);
      toast.success(t("teams.inviteCopied"));
    } catch {
      toast.error(t("common.unknownError"));
    }
  }

  async function onCreate() {
    if (teamIds.length === 0) {
      toast.error(t("teams.pickTeam"));
      return;
    }
    setCreating(true);
    try {
      const { url } = await createInvite(role, teamIds);
      setFresh(url);
      // Try to copy right away. Browsers may refuse after the await (no fresh click), so a
      // failure is silent: the link and the "Copy link" button are shown below.
      const copied = await navigator.clipboard.writeText(url).then(
        () => true,
        () => false,
      );
      toast.success(copied ? `${t("teams.inviteCreated")} · ${t("teams.inviteCopied")}` : t("teams.inviteCreated"));
      await reload();
    } catch (err) {
      toast.error(failText(err));
    } finally {
      setCreating(false);
    }
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>{t("teams.invites")}</CardTitle>
        <CardDescription>{t("teams.invitesHint")}</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        <div className="flex flex-col gap-3 rounded-lg border p-3">
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <span className="text-muted-foreground">{t("teams.inviteRole")}</span>
            <Select items={roles} value={role} onValueChange={(v) => v && setRole(v as Role)}>
              <SelectTrigger size="sm" className="w-28" aria-label={t("teams.inviteRole")}>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="member">{roles.member}</SelectItem>
                <SelectItem value="admin">{roles.admin}</SelectItem>
              </SelectContent>
            </Select>
          </div>
          <fieldset className="flex flex-wrap items-center gap-x-4 gap-y-2 text-sm">
            <legend className="mb-1 text-muted-foreground">{t("teams.inviteTeams")}</legend>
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
          <Button
            className="w-fit"
            onClick={() => void onCreate()}
            disabled={creating || teamIds.length === 0}
            data-testid="create-invite"
          >
            <Link2 />
            {t("teams.createInvite")}
          </Button>
          {fresh && (
            <div className="flex flex-col gap-1">
              <div className="flex items-center gap-2">
                <Input
                  readOnly
                  value={fresh}
                  onFocus={(e) => e.target.select()}
                  className="font-mono text-xs"
                  aria-label={t("teams.invites")}
                  data-testid="invite-link"
                />
                <Button variant="outline" onClick={() => void copy(fresh)}>
                  <Copy />
                  {t("teams.inviteCopy")}
                </Button>
              </div>
              <p className="text-xs text-muted-foreground">{t("teams.inviteOnce")}</p>
            </div>
          )}
        </div>

        {invites.length === 0 ? (
          <p className="text-sm text-muted-foreground">{t("teams.noInvites")}</p>
        ) : (
          <ul className="divide-y rounded-lg border">
            {invites.map((inv) => (
              <li key={inv.id} className="flex flex-wrap items-center gap-2 px-3 py-2 text-sm">
                <Badge variant={inv.status === "valid" ? "default" : "secondary"}>{t(`teams.inviteStatus.${inv.status}`)}</Badge>
                <span>{roles[inv.role]}</span>
                <span className="text-muted-foreground">· {inv.team_names.join(", ")}</span>
                <span className="text-xs text-muted-foreground">
                  · {inv.status === "used" && inv.accepted_by_name
                    ? t("teams.acceptedBy", { name: inv.accepted_by_name })
                    : t("teams.expires", { date: formatDateTime(inv.expires_at, locale) })}
                  {inv.created_by_name && ` · ${t("teams.createdBy", { name: inv.created_by_name })}`}
                </span>
                {inv.status === "valid" && (
                  <Button size="sm" variant="ghost" className="ml-auto" onClick={() => void act(() => revokeInvite(inv.id), t("teams.revoked"))}>
                    {t("teams.revoke")}
                  </Button>
                )}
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
