import { screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { NavLinks } from "@/components/nav-links";
import { setLocation } from "@/test/navigation";
import { mockApi, renderWithClient } from "@/test/render";

const STATS = { counts: {}, total: 0 };

describe("NavLinks", () => {
  it("links to the Profile page", () => {
    mockApi({ "GET /applications/stats": { body: STATS } });
    renderWithClient(<NavLinks />);

    const link = screen.getByRole("link", { name: "Profile" });
    expect(link.getAttribute("href")).toBe("/profile");
    expect(link.className).not.toContain("text-cyan-400");
  });

  it("marks Profile active on /profile, and only Profile", () => {
    setLocation("/profile");
    mockApi({ "GET /applications/stats": { body: STATS } });
    renderWithClient(<NavLinks />);

    expect(screen.getByRole("link", { name: "Profile" }).className).toContain("text-cyan-400");
    expect(screen.getByRole("link", { name: "Applications" }).className).not.toContain("text-cyan-400");
    expect(screen.getByRole("link", { name: "Scheduled" }).className).not.toContain("text-cyan-400");
  });
});
