import { test as base, expect, type Page } from "@playwright/test";

export { expect };

/** What a person does in the app, in their own words. */
export class App {
  constructor(readonly page: Page) {}

  /** Monday morning at Fernhill Studio, whatever happened before. */
  async startOver() {
    await this.page.goto("/");
    const first = this.page.getByRole("button", { name: "Start the demo" });
    await first.or(this.page.getByText(/^Demo: a week/)).waitFor();
    if (await first.isVisible()) {
      await first.click();
    } else {
      await this.openDemo();
      await this.page.getByRole("button", { name: "Start again" }).click();
    }
    await this.page.getByText("It’s Monday morning at Fernhill Studio.").waitFor();
  }

  /** On a phone the demo's buttons are folded away. */
  async openDemo() {
    const button = this.page.getByRole("button", { name: "Next day" });
    if (!(await button.isVisible())) await this.page.getByText(/^Demo: a week/).click();
  }

  async play(scene: string) {
    await this.openDemo();
    const button = this.page.getByRole("button", { name: `Play ${scene}` });
    await button.click();
    await button.waitFor({ state: "detached" });
  }

  async go(screen: string) {
    const menu = this.page.getByRole("navigation", { name: "Screens" });
    await menu.getByRole("link", { name: new RegExp(`^${screen}`) }).click();
  }

  /** The owner's first two decisions: the goal, and the plan for it. */
  async setGoal() {
    const { page } = this;
    const wish = page.getByLabel("Do you need money by a certain day?");
    await wish.fill("I need $12,000 for payroll next Wednesday");
    await page.getByRole("button", { name: "Ask" }).click();
    await page.getByRole("button", { name: "Yes, do that" }).click();
    await page.getByRole("button", { name: "Start this plan" }).click();
    await page.getByText("Your cash goal").waitFor();
  }

  /** Some texts are in the page twice, once for each size, and only one of them shows. */
  seen(text: string | RegExp) {
    return this.page.getByText(text).filter({ visible: true }).first();
  }

  card(title: string) {
    const heading = this.page.getByRole("heading", { name: title });
    return this.page.locator("section", { has: heading }).last();
  }
}

/** Every test also fails if the browser reports an error on the way. */
export const test = base.extend<{ app: App; expected: { errors: RegExp[] } }>({
  // biome-ignore lint/correctness/noEmptyPattern: Playwright wants this first argument
  expected: async ({}, use) => use({ errors: [] }),
  app: async ({ page, expected }, use) => {
    const problems: string[] = [];
    page.on("pageerror", (error) => problems.push(error.message));
    page.on("console", (message) => {
      if (["error", "warning"].includes(message.type())) problems.push(message.text());
    });
    await use(new App(page));
    const unexpected = problems.filter((one) => !expected.errors.some((known) => known.test(one)));
    expect(unexpected).toEqual([]);
  },
});
