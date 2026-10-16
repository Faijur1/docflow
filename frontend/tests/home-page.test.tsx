// @vitest-environment jsdom

/**
 * The public landing page.
 *
 * It serves two audiences arriving for different reasons, and the failure
 * mode is losing one of them.
 *
 * The page previously spoke only to employees: a company that wanted to sign
 * in or register had to already know the URL, so there was no way in from the
 * front door. Adding that route is easy to do by replacing the employee
 * content rather than making room for it - and an employee who has been sent
 * a link about their own documents, checking whether the service is real,
 * would then find a sales page.
 *
 * So these tests pin BOTH: the two company routes exist and point at the real
 * pages, and every piece of employee content is still rendered.
 *
 * They also pin what the page must NOT say. There are no customers to count
 * and no testimonials to quote, and inventing either on a page that asks
 * employers to trust us with other people's employment records would be
 * exactly the wrong place to start.
 */

import { afterEach, describe, expect, it } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";

import HomePage from "@/app/page";

afterEach(() => {
  cleanup();
});

describe("the way in for a company", () => {
  it("offers Sign in, pointing at the login page", () => {
    render(<HomePage />);

    const link = screen.getByRole("link", { name: /^sign in$/i });

    expect(link.getAttribute("href")).toBe("/login");
  });

  it("offers Register your company, pointing at the registration page", () => {
    render(<HomePage />);

    const link = screen.getByRole("link", { name: /register your company/i });

    expect(link.getAttribute("href")).toBe("/register");
  });

  it("marks which section is for employers", () => {
    // The counterpart of the employee heading below. Without it the two
    // buttons sit in an unlabelled card, and a sabotage that removed only
    // this heading passed every other test here.
    render(<HomePage />);

    expect(screen.getByText(/for employers/i)).toBeTruthy();
  });

  it("says what the product does before asking anybody to sign in", () => {
    render(<HomePage />);

    // The one claim the page makes, and the one the code enforces.
    expect(
      screen.getByText(/nothing moves until the employee has seen/i),
    ).toBeTruthy();
  });

  it("says registration is reviewed by a person", () => {
    // Somebody deciding whether to register deserves to know that
    // "Register" is not immediate access. Finding that out afterwards is a
    // worse experience than reading it here.
    render(<HomePage />);

    expect(screen.getByText(/reviewed by a person/i)).toBeTruthy();
    expect(screen.getByText(/not immediate/i)).toBeTruthy();
  });
});

describe("the employee content survives", () => {
  it("still explains what to do with a consent email", () => {
    render(<HomePage />);

    expect(
      screen.getByText(/open the link in that email to review the request/i),
    ).toBeTruthy();
    expect(screen.getByText(/personal to you and expires/i)).toBeTruthy();
  });

  it("still says the documents never pass through us", () => {
    render(<HomePage />);

    expect(
      screen.getByText(/move directly between the two employers/i),
    ).toBeTruthy();
  });

  it("still offers the withdrawal route", () => {
    render(<HomePage />);

    const link = screen.getByRole("link", { name: /withdraw consent/i });

    expect(link.getAttribute("href")).toBe("/consent/withdraw");
    expect(screen.getByText(/without giving a reason/i)).toBeTruthy();
  });

  it("tells an employee they need no account", () => {
    // Otherwise the two buttons above read as a wall they have to get past.
    render(<HomePage />);

    expect(screen.getByText(/you do not need an account/i)).toBeTruthy();
  });

  it("marks which section is for employees", () => {
    render(<HomePage />);

    expect(screen.getByText(/if you are an employee/i)).toBeTruthy();
  });
});

describe("what the page does not claim", () => {
  it("invents no customers, numbers, testimonials or badges", () => {
    const { container } = render(<HomePage />);
    const text = container.textContent ?? "";

    for (const phrase of [
      "trusted by",
      "customers",
      "companies use",
      "testimonial",
      "ISO 27001",
      "SOC 2",
      "bank-grade",
      "military-grade",
      "award",
    ]) {
      expect(text.toLowerCase()).not.toContain(phrase.toLowerCase());
    }
  });

  it("makes no claim about scanning documents", () => {
    // Nothing is scanned for malware. That is disclosed where it matters -
    // the pilot disclosure and the collect screen - and a landing page is not
    // the place to raise it, but it is certainly not the place to imply the
    // opposite.
    const { container } = render(<HomePage />);
    const text = (container.textContent ?? "").toLowerCase();

    expect(text).not.toContain("scan");
    expect(text).not.toContain("virus");
    expect(text).not.toContain("malware");
  });

  it("does not promise encryption it would have to qualify", () => {
    // Documents in custody are encrypted, but saying so plainly on a landing
    // page invites "end to end", which this is not.
    const { container } = render(<HomePage />);
    const text = (container.textContent ?? "").toLowerCase();

    expect(text).not.toContain("end-to-end");
    expect(text).not.toContain("end to end");
  });
});
