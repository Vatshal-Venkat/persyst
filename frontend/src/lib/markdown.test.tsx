import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { Markdown, parseMarkdown } from "./markdown";

describe("parseMarkdown", () => {
  it("splits paragraphs, lists and tables", () => {
    const blocks = parseMarkdown(
      [
        "There were **42** orders.",
        "Second line of the same paragraph.",
        "",
        "- EU: 20",
        "- NA: 22",
        "",
        "1. First",
        "2. Second",
        "",
        "| Region | Orders |",
        "|---|---:|",
        "| EU | 20 |",
        "| NA | 22 |",
      ].join("\n"),
    );
    expect(blocks.map((b) => b.type)).toEqual(["p", "ul", "ol", "table"]);
    expect(blocks[0]).toEqual({ type: "p", text: "There were **42** orders. Second line of the same paragraph." });
    expect(blocks[1]).toEqual({ type: "ul", items: ["EU: 20", "NA: 22"] });
    expect(blocks[3]).toEqual({ type: "table", head: ["Region", "Orders"], rows: [["EU", "20"], ["NA", "22"]] });
  });

  it("parses headings", () => {
    expect(parseMarkdown("## Summary")).toEqual([{ type: "h", text: "Summary" }]);
    expect(parseMarkdown("### **Bold title**")).toEqual([{ type: "h", text: "Bold title" }]);
  });
});

describe("<Markdown>", () => {
  it("renders bold, code and tables as elements", () => {
    const { container } = render(<Markdown text={"Total **$200.50** from `orders`.\n\n| a | b |\n|---|---|\n| 1 | 2 |"} />);
    expect(container.querySelector("strong")?.textContent).toBe("$200.50");
    expect(container.querySelector("code")?.textContent).toBe("orders");
    expect(container.querySelectorAll("td")).toHaveLength(2);
  });

  it("never renders raw HTML", () => {
    const { container } = render(<Markdown text={'<img src=x onerror="alert(1)"> <script>alert(1)</script>'} />);
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector("script")).toBeNull();
    expect(container.textContent).toContain("<img src=x");
  });

  it("wraps words with an increasing --i index for the reveal", () => {
    const { container } = render(<Markdown text="one two **three**" words />);
    const words = [...container.querySelectorAll<HTMLSpanElement>(".w")];
    expect(words.map((w) => w.textContent)).toEqual(["one", "two", "three"]);
    expect(words.map((w) => w.style.getPropertyValue("--i"))).toEqual(["0", "1", "2"]);
    // Full text is in the DOM from the start (screen readers, copy).
    expect(container.textContent).toBe("one two three");
  });

  it("turns the first mention of an item into a pill link", () => {
    render(<Markdown text="APP-12 is open and APP-12 is urgent." mentions={[{ label: "APP-12", href: "https://jira.example.com/browse/APP-12" }]} />);
    const links = screen.getAllByRole("link");
    expect(links).toHaveLength(1);
    expect(links[0]).toHaveAttribute("href", "https://jira.example.com/browse/APP-12");
    expect(links[0]).toHaveTextContent("APP-12 ↗");
  });

  it("renders markdown links and bare URLs as safe new-tab anchors", () => {
    render(
      <Markdown
        text={'See the [“chat” commit](https://github.com/o/r/commit/abc) and https://example.com/docs.'}
      />,
    );
    const links = screen.getAllByRole("link");
    expect(links).toHaveLength(2);
    expect(links[0]).toHaveAttribute("href", "https://github.com/o/r/commit/abc");
    expect(links[0]).toHaveTextContent("“chat” commit");
    expect(links[0]).toHaveAttribute("target", "_blank");
    expect(links[0]).toHaveAttribute("rel", "noreferrer noopener");
    // Trailing full stop stays outside the bare link.
    expect(links[1]).toHaveAttribute("href", "https://example.com/docs");
  });

  it("links inside bold still work", () => {
    render(<Markdown text="**[report](https://example.com/r)**" />);
    expect(screen.getByRole("link")).toHaveAttribute("href", "https://example.com/r");
  });

  it("never links non-http schemes", () => {
    const { container } = render(<Markdown text="[click](javascript:alert(1)) [x](data:text/html,hi)" />);
    expect(container.querySelector("a")).toBeNull();
  });
});
