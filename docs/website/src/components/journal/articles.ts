// js-yaml is a devDependency; Vite bundles it into the site like any other import.
import { CORE_SCHEMA, load } from "js-yaml";

export const CATEGORIES = ["Lab Note", "Methodology", "Case Study"] as const;
export type Category = (typeof CATEGORIES)[number];

export interface Author {
  name: string;
  role: string;
}

export interface Article {
  id: string;
  title: string;
  subtitle: string;
  date: string;
  readTime: string;
  category: Category;
  tags: string[];
  excerpt: string;
  authors: Author[];
  /** Markdown after the front-matter. */
  body: string;
}

export interface JournalIndex {
  articles: Article[];
  /** One message per content file that failed to load. */
  errors: string[];
}

const FRONT_MATTER = /^---\r?\n([\s\S]*?)\r?\n---[ \t]*(?:\r?\n|$)/;
const STRING_FIELDS = ["id", "title", "subtitle", "date", "readTime", "excerpt"] as const;

function fileStem(path: string): string {
  return (path.split("/").pop() ?? path).replace(/\.md$/, "");
}

/** Parse one content file; throws with the file and field on bad front-matter. */
export function parseArticle(path: string, raw: string): Article {
  const fail = (msg: string): never => {
    throw new Error(`${path}: ${msg}`);
  };
  const match = FRONT_MATTER.exec(raw);
  if (!match) fail("missing --- front-matter block");
  let meta: unknown;
  try {
    // CORE_SCHEMA keeps `date: 2026-08-15` a string instead of a Date.
    meta = load(match![1], { schema: CORE_SCHEMA, filename: path });
  } catch (err) {
    fail(`invalid front-matter YAML (${(err as Error).message})`);
  }
  if (typeof meta !== "object" || meta === null || Array.isArray(meta)) fail("front-matter must be a mapping");
  const m = meta as Record<string, unknown>;
  for (const key of STRING_FIELDS) {
    if (typeof m[key] !== "string" || !(m[key] as string).trim()) fail(`"${key}" must be a non-empty string`);
  }
  if (m.id !== fileStem(path)) fail(`"id" must match the file name "${fileStem(path)}"`);
  if (!/^\d{4}-\d{2}-\d{2}$/.test(m.date as string)) fail('"date" must be YYYY-MM-DD');
  if (!(CATEGORIES as readonly unknown[]).includes(m.category)) {
    fail(`"category" must be one of: ${CATEGORIES.join(", ")}`);
  }
  // An unquoted `- #tag` is a YAML comment, which leaves a null entry behind.
  if (!Array.isArray(m.tags) || !m.tags.every((t) => typeof t === "string")) {
    fail('"tags" must be a list of strings (quote tags that start with #)');
  }
  const authorsOk =
    Array.isArray(m.authors) &&
    m.authors.length > 0 &&
    m.authors.every(
      (a) => typeof a === "object" && a !== null && typeof a.name === "string" && typeof a.role === "string",
    );
  if (!authorsOk) fail('"authors" must be a non-empty list of {name, role}');

  return {
    id: m.id as string,
    title: m.title as string,
    subtitle: m.subtitle as string,
    date: m.date as string,
    readTime: m.readTime as string,
    category: m.category as Category,
    tags: m.tags as string[],
    excerpt: m.excerpt as string,
    authors: (m.authors as Author[]).map(({ name, role }) => ({ name, role })),
    body: raw.slice(match![0].length),
  };
}

/** Newest first; same-day articles keep id order. */
export function loadArticles(files: Record<string, string>): JournalIndex {
  const articles: Article[] = [];
  const errors: string[] = [];
  for (const [path, raw] of Object.entries(files)) {
    try {
      articles.push(parseArticle(path, raw));
    } catch (err) {
      errors.push((err as Error).message);
    }
  }
  articles.sort((a, b) => b.date.localeCompare(a.date) || a.id.localeCompare(b.id));
  return { articles, errors };
}

const CONTENT = import.meta.glob<string>(["../../content/journal/*.md", "!**/README.md"], {
  query: "?raw",
  import: "default",
  eager: true,
});

export const JOURNAL: JournalIndex = loadArticles(CONTENT);
