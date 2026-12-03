type ScopeProject = { id: string; name: string; archived: boolean };

export function scopeSummary(
  scope: string[] | null,
  projects: ScopeProject[],
): string {
  if (!scope) return "All projects";
  const names = scope.map(
    (id) => projects.find((p) => p.id === id)?.name ?? "Removed project",
  );
  return names.length > 3
    ? names.length + " projects"
    : "Only " + names.join(", ");
}

// null: every project, including later ones. A list: only those projects.
export function ProjectScope({
  label,
  projects,
  value,
  onChange,
}: {
  label: string;
  projects: ScopeProject[];
  value: string[] | null;
  onChange: (value: string[] | null) => void;
}) {
  return (
    <div className="project-scope">
      <label>
        {label}
        <select
          value={value ? "selected" : "all"}
          onChange={(e) => onChange(e.target.value === "all" ? null : [])}
        >
          <option value="all">All projects, including new ones</option>
          <option value="selected" disabled={!projects.length}>
            Selected projects only
          </option>
        </select>
      </label>
      {value && (
        <fieldset>
          <legend>Projects this agent can use</legend>
          {projects.map((p) => (
            <label className="check" key={p.id}>
              <input
                type="checkbox"
                checked={value.includes(p.id)}
                onChange={(e) =>
                  onChange(
                    e.target.checked
                      ? [...value, p.id]
                      : value.filter((id) => id !== p.id),
                  )
                }
              />
              {p.name}
              {p.archived ? " (archived)" : ""}
            </label>
          ))}
          {!value.length && (
            <p className="muted small">Select at least one project.</p>
          )}
        </fieldset>
      )}
    </div>
  );
}
