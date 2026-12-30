// What the page knows about the scan, and which part of it is shown.

export const info = { tools: [], rules: [], severities: [], phrases: [] };
export const label = (tool) => (tool === "custom" ? "Your own phrases" : info.tools.find((t) => t.id === tool)?.label ?? tool);
export const knownTools = () => info.tools.filter((tool) => tool.id !== "generic"); // that one stands for any of them

export const VIEWS = {
  clean: { title: "To clean", icon: "erase", actions: ["move", "strip"], note: "Files go to a backup. Text that credits a tool is removed, and your own phrases are replaced or removed. Untick what you want to keep." },
  sentences: { title: "Inside sentences", icon: "cut", actions: ["suggest"], note: "These sentences credit a tool and also say other things, so none of them is ticked for you. Cleaning cuts out only the tool's name." },
  reported: { title: "Only reported", icon: "see", actions: ["report"], note: "Your program or your text may need these, so none of them is ticked for you. Tick those that you want to change. In the review you remove the words or put others in their place." },
};
export const viewOf = (finding) => Object.keys(VIEWS).find((view) => VIEWS[view].actions.includes(finding.action));

/** What cleaning does with a result, in the order in which it is shown. */
export const FATES = {
  move: ["file goes to the backup", "files and folders go to the backup"], strip: ["text is removed", "texts are removed"],
  replace: ["text is replaced", "texts are replaced"],
  suggest: ["inside a sentence, for you to decide", "inside sentences, for you to decide"], report: ["only reported", "only reported"],
};
export const fateOf = (finding) => (finding.action === "strip" && finding.replacement ? "replace" : finding.action);

export const scan = {
  id: null, root: "", running: false, stopping: false, ended: Promise.resolve(), summary: "",
  findings: [], // in the order they were found, which is also how the server numbers them
  kept: new Set(), // numbers the user does not want to clean, or has not decided about
  hidden: new Set(), // numbers the user marked as no trace
  opening: false, // it is an earlier scan whose results are shown again
  outdated: false, // the user's phrases have changed since
};
/** Whether a result can be ticked. The name of a file stays as it is, and so do the words that the user has put somewhere. */
export const cleanable = (index) => !scan.findings[index].stays;
/** Whether nothing happens to a result until the user ticks it. */
export const waits = ({ action }) => action === "suggest" || action === "report";

const NONE = "No extension", FOLDER = "Folders";
/** The kind of a file by the end of its name, such as ".md". A number there is a version or a date. */
export const typeOf = (path) => (path.endsWith("/") ? FOLDER : /[^/](\.(?=[\w+-]*[a-z])[\w+-]{1,12})$/i.exec(path)?.[1].toLowerCase() ?? NONE);

/** Which kinds of files are shown: only the named ones, or all others. A kind that a scan comes to later is one of the others. */
export const EVERY_TYPE = { only: false, named: new Set() };
export const showsType = (type) => filter.types.named.has(type) === filter.types.only;

export const filter = {
  view: "clean", picked: false, text: "", tool: null, types: EVERY_TYPE, phrase: null, sure: new Set(["high", "medium"]),
  folder: "", here: false, // only what is right in that folder, and not in one of its folders
};

export const HERE = "./"; // stands for that among the folders
/** The folder right below the chosen one that a path is in. */
export function folderOf(path) {
  const at = path.indexOf("/", filter.folder.length);
  return at >= 0 && at < path.length - 1 ? path.slice(0, at + 1) : HERE;
}

export const narrowed = () => Boolean(filter.text || filter.tool || filter.folder || filter.here || filter.types !== EVERY_TYPE || filter.phrase);
/** Whether something is left out that the scan has found, apart from what only names a tool. */
export const filtering = () => narrowed() || !filter.sure.has("high") || !filter.sure.has("medium");

export const wide = matchMedia("(min-width: 84.01rem)"); // there is room for the open result and the charts beside the list

const searched = new WeakMap();
/** Which of the filters let a finding through. The view is not one of them: it only decides where to look. */
export function passes(finding) {
  if (filter.text && !searched.has(finding)) searched.set(finding, `${finding.path}\n${finding.match ?? ""}\n${finding.description}`.toLowerCase());
  return {
    text: !filter.text || searched.get(finding).includes(filter.text),
    tool: !filter.tool || finding.llm === filter.tool,
    phrase: !filter.phrase || finding.id === filter.phrase.id || Boolean(finding.covers?.includes(filter.phrase.id)),
    folder: finding.path.startsWith(filter.folder),
    here: !filter.here || folderOf(finding.path) === HERE,
    type: filter.types === EVERY_TYPE || showsType(typeOf(finding.path)),
    sure: filter.sure.has(finding.confidence),
  };
}

const watchers = [];
export const onFilter = (run) => watchers.push(run);
export function setFilter(changes) {
  Object.assign(filter, changes);
  for (const run of watchers) run();
}
export function setSure(level, on) {
  if (on) filter.sure.add(level);
  else filter.sure.delete(level);
  setFilter({});
}
