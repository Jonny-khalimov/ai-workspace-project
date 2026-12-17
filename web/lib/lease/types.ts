/** The API's shapes (api/apps/lease/schemas.py). Every text comes in both languages. */

import type { Locale } from "@/lib/i18n";

export type Text = { ko: string; en: string };
export const pick = (text: Text, locale: Locale) => text[locale];

export type LeaseType = "jeonse" | "wolse" | "banjeonse";
export type BuildingType = "apartment" | "villa" | "officetel" | "detached" | "other";
export type EncumbranceKind =
  | "seizure"
  | "provisional_seizure"
  | "injunction"
  | "trust"
  | "auction"
  | "provisional_registration"
  | "tenant_registration"
  | "other";
export type Status = "ok" | "caution" | "high" | "unknown";
export type FieldState = "high" | "medium" | "low" | "missing" | "edited";
export type Meta = Record<string, { state: FieldState; page: number | null }>;

export type Clause = { text: string; text_en: string | null; page: number | null; flagged: boolean };

export type ContractFacts = {
  lease_type: LeaseType | null;
  address: string | null;
  building_type: BuildingType | null;
  structure: string | null;
  area_m2: number | null;
  deposit: number | null;
  monthly_rent: number | null;
  down_payment: number | null;
  down_payment_date: string | null;
  interim_payment: number | null;
  interim_date: string | null;
  balance: number | null;
  balance_date: string | null;
  start_date: string | null;
  end_date: string | null;
  landlord: string | null;
  tenant: string | null;
  agent: string | null;
  clauses: Clause[];
};

export type Encumbrance = { kind: EncumbranceKind; registered_on: string | null; cancelled: boolean; page: number | null };
export type Mortgage = { max_claim: number | null; registered_on: string | null; cancelled: boolean; page: number | null };

export type RegistryFacts = {
  address: string | null;
  issue_date: string | null;
  owners: string[];
  encumbrances: Encumbrance[];
  mortgages: Mortgage[];
};

export type Facts = {
  session: string;
  contract: ContractFacts;
  contract_meta: Meta;
  registry: RegistryFacts | null;
  registry_meta: Meta;
};
export type Extraction = Facts & { needs_review: string[]; injection_flagged: boolean };

export type Evidence = { label: Text; value: Text; source: "contract" | "registry" | "market" | "calculation"; page: number | null };

export type Check = {
  id: string;
  group: "price" | "registry" | "contract" | "clauses";
  status: Status;
  title: Text;
  finding: Text;
  evidence: Evidence[];
  why: Text;
  action: Text;
  sources: string[];
  explanation: Text | null;
};

export type Comparable = {
  name: string | null;
  dong: string;
  jibun: string | null;
  area_m2: number;
  floor: string | null;
  built: number | null;
  deal_date: string;
  price: number;
  direct: boolean;
};

export type Report = {
  id: string;
  created_at: string;
  overall: Status;
  summary: Text;
  by_ai: boolean;
  disclaimer: Text;
  checks: Check[];
  valuation: {
    status: string;
    basis: "same_building" | "nearby" | null;
    estimated_value: number | null;
    comparables: Comparable[];
    deals_used: number;
    months: number;
    incomplete: boolean;
    resolved_address: string | null;
  };
  contract: ContractFacts;
  contract_meta: Meta;
  registry: RegistryFacts | null;
  registry_meta: Meta;
  sources: { id: string; title: Text; url: string }[];
  sources_reviewed_on: string;
  next_steps: { text: Text; sources: string[] }[];
  injection_flagged: boolean;
};

/** The server stores nothing: we send the report back with its signature to ask or to download. */
export type SignedReport = { report: Report; signature: string };

export type Citation = { id: string; label: Text; page: number | null };
export type Answer = { found: boolean; answer: string; citations: Citation[] };
export type ChatTurn = { role: "user" | "assistant"; text: string };
