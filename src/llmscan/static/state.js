// What the page knows about the scan, and which part of it is shown.

export const info = { tools: [], rules: [], severities: [] };
export const label = (tool) => info.tools.find((t) => t.id === tool)?.label ?? tool;
export const knownTools = () => info.tools.filter((tool) => tool.id !== "generic"); // that one stands for any of them

export const VIEWS = {
  clean: { title: "To clean", icon: "erase", actions: ["move", "strip"], note: "Files go to a backup, and the text that credits a tool is removed. Untick what you want to keep." },
  sentences: { title: "Inside sentences", icon: "cut", actions: ["suggest"], note: "These sentences credit a tool and also say other things, so none of them is ticked for you. Cleaning cuts out only the tool's name." },
  reported: { title: "Only reported", icon: "see", actions: ["report"], note: "Cleaning does not touch these, because your program or your text may need them." },
};
export const viewOf = (finding) => Object.keys(VIEWS).find((view) => VIEWS[view].actions.includes(finding.action));

export const scan = {
  id: null, root: "", running: false, stopping: false, ended: Promise.resolve(), summary: "",
  findings: [], // in the order they were found, which is also how the server numbers them
  kept: new Set(), // numbers the user does not want to clean
  hidden: new Set(), // numbers the user marked as no trace
};
export const cleanable = (index) => scan.findings[index].action !== "report";

export const filter = { view: "clean", picked: false, text: "", tool: null, folder: "", sure: new Set(["high", "medium"]) };

const searched = new WeakMap();
/** Which of the filters let a finding through. The view is not one of them: it only decides where to look. */
export function passes(finding) {
  if (filter.text && !searched.has(finding)) searched.set(finding, `${finding.path}\n${finding.match ?? ""}\n${finding.description}`.toLowerCase());
  return {
    text: !filter.text || searched.get(finding).includes(filter.text),
    tool: !filter.tool || finding.llm === filter.tool,
    folder: finding.path.startsWith(filter.folder),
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
