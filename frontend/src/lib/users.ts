// Shaping what was typed into /users bodies. The server validates and normalises; these only
// mirror its rules closely enough to preview them.

/** The slug the server derives from a name: lowercase, runs of other characters to "-", trimmed. */
export function slugify(name: string): string {
  return name
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "");
}

/** "Connected job emails" as typed (one per line; commas work too) → the list to send. */
export function parseEmails(text: string): string[] {
  return text
    .split(/[\n,]/)
    .map((s) => s.trim())
    .filter(Boolean);
}
