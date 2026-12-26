# Interface design

One stylesheet (`frontend/app/globals.css`) holds every token and component class; pages use the parts in `components/ui.tsx`,
`charts.tsx`, `icons.tsx` and `AgentTree.tsx`. The reference for the style is Stripe's agentic commerce page: a white ruled page, light
type, two-tone headlines, dark product panels on a violet field. No Stripe asset, text, exact color or typeface is used.

| Decision | Why |
|---|---|
| Sections sit on the page behind a hairline (`Card`); only things you operate get a box | a page of identical cards has no hierarchy |
| Two-tone headlines: the title in ink, the rest of the sentence in slate (`.page-head`, `.two-tone`) | one line says what the page is and what it is for |
| Violet appears as a field only behind the run canvas and the front page's panels (`--frame`) | the color marks the product, and stays out of the data |
| Large type is light (450), corners are 4 to 6 px | big and bold at once shouts, and round corners look soft next to ruled tables |
| `/` is a front page for someone who has never seen FinAgent; the overview is at `/overview/` | a shared link has to explain itself |
| KPIs share one ruled ribbon (`.kpis`) | figures are compared, so they belong in one block |
| "On track" is plain text; only Watch and Off target are filled | color should lead the eye to what needs attention |
| The run canvas is dark in both themes, with its own tokens | it is the signature of the product, and buttons or panels placed inside follow automatically |
| Agents are joined by right-angled rails, not free curves | shared rails show fan-out and fan-in, and never cross a step |
| Map and Timeline are two views of the same recorded events | the map shows who waited for whom, the timeline shows what ran in parallel |
| Hanken Grotesk, bundled with the app (SIL Open Font License) | equal-width digits align in columns, and the content policy blocks outside font hosts |
| Figures on the front page are fixed text, checked against a real run by `tests/test_front_page.py` | it must load at once, and never drift from what the agents answer |
| Agents come first in the navigation | Agent Studio is the product; the dashboards are its context |

## Rules
- Use tokens, never a hex value in a page. Status colors (`--good`, `--warning`, `--serious`, `--critical`) mean state and always come
  with a word or glyph. Chart series use `--s1`..`--s5` in fixed order per entity (`lib/format.ts`).
- Every page keeps the synthetic-data label and the line that says which model and warehouse are in use.
- Sentence case, no all-caps labels. Join facts with space, not with middle dots.
- A click target in the map is a button for the keyboard too (`press` in `AgentTree.tsx`).
- Plain scrolling over the map scrolls the page; Ctrl or Cmd and scroll zooms.
- Phones (under 860 px) get a menu drawer, and a run opens as a timeline.

## Checked
Text tokens meet WCAG AA contrast on the surfaces they are used on. axe-core (WCAG 2.1 A and AA) found no violations on the 13 pages in
light and dark, with a run and an alert open (2026-12-26). It covers what a tool can detect, not a full accessibility review.
