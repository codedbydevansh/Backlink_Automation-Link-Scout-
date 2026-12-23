import { ChevronRight } from "lucide-react";
import { useState } from "react";
import type { Policy, SiteDetail } from "../api/client";
import { cx } from "../lib/cx";
import { count, shortDate, withoutScheme } from "../lib/format";
import { PRICING } from "../lib/filters";
import { ExternalLink } from "../ui/basics";

type Article = SiteDetail["articles"][number];

/** The exact sentence the site wrote about links. Always plain text. */
export function PolicySentence({ policy }: { policy: Policy | null }) {
  if (!policy?.sentence) return <p className="text-text-3">No sentence about links was found on this site.</p>;
  return (
    <figure>
      <blockquote className="wrap-any border-l-2 border-line-strong pl-3 text-text">{policy.sentence}</blockquote>
      {policy.sentence_url && (
        <figcaption className="mt-1 pl-3.5 text-meta"><ExternalLink url={policy.sentence_url} /></figcaption>
      )}
    </figure>
  );
}

export function GuidelineFacts({ site }: { site: SiteDetail }) {
  const g = site.guidelines;
  if (!g) return <p className="text-text-3">No guest post page was found.</p>;
  const facts: [string, string | null][] = [
    ["Topics", g.topics.join(", ") || null],
    ["Word count", g.word_count],
    ["Pricing", PRICING[g.pricing] ?? g.pricing],
    ...(g.pricing_text ? [["Pricing text", g.pricing_text] as [string, string]] : []),
  ];
  return (
    <div className="flex flex-col gap-2">
      {g.summary && <p className="wrap-any text-text-2">{g.summary}</p>}
      <dl className="grid grid-cols-[96px_1fr] gap-x-3 gap-y-1">
        {facts.map(([name, value]) => (
          <div key={name} className="contents">
            <dt className="text-text-3">{name}</dt>
            <dd className={cx("wrap-any", value ? "text-text" : "text-text-3")}>{value ?? "Not stated"}</dd>
          </div>
        ))}
        <dt className="text-text-3">Page</dt>
        <dd><ExternalLink url={g.url} /></dd>
      </dl>
    </div>
  );
}

function ArticleItem({ article, startOpen }: { article: Article; startOpen: boolean }) {
  const [open, setOpen] = useState(startOpen);
  const seen = article.followed + article.not_followed;
  return (
    <li className="border-t border-line first:border-t-0">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
        className="press flex min-h-9 w-full items-center gap-2 rounded-control py-1.5 text-left hover:bg-hover"
      >
        <ChevronRight size={13} aria-hidden className={cx("press shrink-0 text-text-3", open && "rotate-90")} />
        <span className={cx("wrap-any min-w-0 flex-1 text-text", !open && "line-clamp-2")}>{article.title || withoutScheme(article.url)}</span>
        <span className="shrink-0 pr-1 text-meta text-text-3">
          {!article.guest_sign ? "Not counted: no guest author" : seen ? [article.followed && `${article.followed} followed`, article.not_followed && `${article.not_followed} nofollow`].filter(Boolean).join(", ") : "No outside links"}
        </span>
      </button>
      {open && (
        <div className="pb-3 pl-5">
          <p className="mb-2 text-meta text-text-3">
            {article.guest_sign && <>Guest article ({article.guest_sign}) · </>}
            {article.published_at && <>{shortDate(article.published_at)} · </>}
            {article.noindex && <>Hidden from search engines (noindex) · </>}
            <ExternalLink url={article.url} />
          </p>
          {article.links.length > 0 && (
            <ul className="flex flex-col gap-1.5">
              {article.links.map((link, i) => (
                <li key={i} className="grid grid-cols-[1fr_auto] items-baseline gap-3">
                  <span className="min-w-0">
                    {link.anchor && <span className="wrap-any mr-1.5 text-text-2">{link.anchor}</span>}
                    <ExternalLink url={link.url} className="text-meta" />
                  </span>
                  <span className="text-right text-meta">
                    <span className={link.followed ? "text-text" : "text-text-3"}>{link.redirect ? "Redirect, not counted" : link.followed ? "Followed" : "Nofollow"}</span>
                    <code className="ml-2 font-mono text-text-3">{link.rel.length ? `rel="${link.rel.join(" ")}"` : "no rel"}</code>
                  </span>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </li>
  );
}

export function Articles({ site, open = false }: { site: SiteDetail; open?: boolean }) {
  if (!site.articles.length) return <p className="text-text-3">No article could be checked.</p>;
  return (
    <ul>
      {site.articles.map((a) => (
        <ArticleItem key={`${site.site.id}-${a.url}`} article={a} startOpen={open} />
      ))}
    </ul>
  );
}

export const linkSummary = (p: Policy) => {
  const seen = p.followed_sites + p.not_followed_sites;
  if (!seen) return "No links in guest articles";
  const places = p.bio_total && p.article_total
    ? ` (author box ${p.bio_followed} of ${p.bio_total}, article text ${p.article_followed} of ${p.article_total})` : "";
  const newest = p.newest_article ? `. Newest: ${shortDate(p.newest_article)}` : "";
  return `${p.followed_sites} of ${count(seen, "linked site")} in guest articles followed${places}${newest}`;
};
