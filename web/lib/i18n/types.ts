import type { career } from "@/lib/i18n/messages/ko/career";
import type { core } from "@/lib/i18n/messages/ko/core";
import type { landing } from "@/lib/i18n/messages/ko/landing";
import type { lease } from "@/lib/i18n/messages/ko/lease";
import type { workspace } from "@/lib/i18n/messages/ko/workspace";

export type Locale = "ko" | "en";

/**
 * The dictionary is split into parts ("namespaces") so a page downloads only the text it shows:
 *   core      every page        landing  /         lease  /lease
 *   career    /career           workspace /workspace/*
 * Types are erased at build time, so importing them here costs no bytes.
 */
type Korean = { core: typeof core; landing: typeof landing; lease: typeof lease; career: typeof career; workspace: typeof workspace };
export type Namespace = keyof Korean;

/** Korean's shape with every text widened to `string` (Korean itself is `as const`). */
type Widen<T> = { [K in keyof T]: T[K] extends string ? string : Widen<T[K]> };
export type Messages<N extends Namespace> = Widen<Korean[N]>;

/** Some namespaces of one language, e.g. { core, lease }. */
export type Bundle = { [N in Namespace]?: Messages<N> };

type UnionToIntersection<U> = (U extends unknown ? (x: U) => void : never) extends (x: infer I) => void ? I : never;
/** Every namespace merged: { app, common, …, lease, career, … }. */
export type Dict = UnionToIntersection<{ [N in Namespace]: Messages<N> }[Namespace]>;

/** "chat.send" | "docs.list.total" | ... : every leaf path of the dictionary. */
type Leaves<T, P extends string = ""> = {
  [K in keyof T & string]: T[K] extends string ? `${P}${K}` : Leaves<T[K], `${P}${K}.`>;
}[keyof T & string];
export type MessageKey = Leaves<Dict>;
export type Params = Record<string, string | number>;
export type Translate = (key: MessageKey, params?: Params) => string;
