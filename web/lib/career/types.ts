/** The shapes of the career engine (api/core/career/schemas.py), used by /career and /workspace/hiring. */

import type { Text } from "@/lib/public-page";

/** Where something was found: "L12" = line 12 of the resume, "repo1:README.md" = a file of a project. */
export type Evidence = { ref: string; quote: string; page: number | null };
export type Line = { n: number; text: string; section: string; page: number | null };
export const EDUCATION_LEVELS = ["none", "highschool", "associate", "bachelor", "master", "doctor"] as const;
export type EducationLevel = (typeof EDUCATION_LEVELS)[number];

export type Requirement = {
  id: string;
  text: string;
  required: boolean;
  skills: string[];
  match: "all" | "any";
  weight: number;
  aliases: Record<string, string[]>;
};

export type RequirementResult = {
  id: string;
  text: string;
  required: boolean;
  status: "met" | "weak" | "missing" | "unscored";
  score: number | null;
  weight: number;
  matched: string[];
  missing: string[];
  evidence: Evidence[];
  note: Text;
};
export type Component = {
  id: "required" | "preferred" | "experience" | "education" | "portfolio";
  label: Text;
  score: number;
  weight: number;
  points: number;
  detail: Text;
  evidence: Evidence[];
};
export type MatchResult = {
  total: number;
  components: Component[];
  requirements: RequirementResult[];
  years: number;
  education: EducationLevel;
};

export type FactItem = { text: string; evidence: Evidence[] };
export type Profile = {
  education: FactItem[];
  career: { company: string; role: string; period: string; achievements: string[]; evidence: Evidence[] }[];
  projects: { name: string; description: string; tech: string[]; role: string; results: string[]; evidence: Evidence[] }[];
  skills: string[];
  certificates: FactItem[];
  languages: FactItem[];
  links: number;
};

export type Point = { text: Text; evidence: Evidence[] };
export type ProjectReview = {
  id: string;
  kind: "repo" | "site" | "pdf";
  title: string;
  url: string | null;
  languages: string[];
  stars: number | null;
  signals: { id: string; status: "good" | "partial" | "missing" | "unknown"; note: Text; evidence: Evidence[] }[];
  scores: {
    criterion: "impact" | "depth" | "relevance" | "documentation" | "completeness" | "ownership";
    score: number;
    comment: Text;
    evidence: Evidence[];
    by_ai: boolean;
  }[];
};
export type PortfolioReview = {
  projects: ProjectReview[];
  summary: Text;
  strengths: Point[];
  improvements: Point[];
  recommendations: Point[];
  coverage: { label: string; status: "read" | "partial" | "skipped"; reason: Text }[];
  limit_note: Text;
  rating: number | null;
  by_ai: boolean;
};

export const QUESTION_GROUPS = ["technical", "project", "behavioral", "company", "gap"] as const;
export type Question = {
  group: (typeof QUESTION_GROUPS)[number];
  question: Text;
  why: Text;
  good_answer: Text;
  /** Job seekers only: an outline made from their own experience. */
  outline: Text | null;
  evidence: Evidence[];
};

export type LetterReview = {
  item: {
    id: string;
    kind: "motivation" | "growth" | "competency" | "aspiration" | "personality" | "other";
    title: string;
    text: string;
    with_spaces: number;
    without_spaces: number;
    limit: number | null;
  };
  feedback: { good: Text; improve: Text; rewrite: string | null; rejected: boolean } | null;
};

export type CareerReport = {
  id: string;
  created_at: string;
  posting: { title: string; company: string; duties: string[]; requirements: Requirement[]; tech_stack: string[] };
  profile: Profile;
  match: MatchResult;
  advice: {
    gaps: { id: string; text: string; required: boolean; status: "missing" | "weak"; show: Text; learn: Text }[];
    improvements: { kind: string; title: Text; detail: Text; evidence: Evidence[]; example: string | null }[];
    by_ai: boolean;
  };
  letter: LetterReview[];
  portfolio: PortfolioReview | null;
  questions: Question[];
  lines: Line[];
  removed: string[];
  injection_flagged: boolean;
  disclaimer: Text;
};
export type SignedReport = { report: CareerReport; signature: string };
export type Answer = { found: boolean; answer: string; citations: { id: string; label: Text }[] };
