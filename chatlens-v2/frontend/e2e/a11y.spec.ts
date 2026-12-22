import { test, expect, type Page } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";

async function mockApi(page: Page) {
  await page.route("**/api/**", async (route) => {
    const url = route.request().url();
    if (url.includes("/api/auth/me")) {
      return route.fulfill({ json: { authenticated: false, email: null } });
    }
    if (url.includes("/api/chats")) {
      return route.fulfill({ json: [] });
    }
    if (url.includes("/api/stats")) {
      return route.fulfill({ json: { total_messages: 0, total_chats: 0 } });
    }
    if (url.includes("/api/global_summarize")) {
      return route.fulfill({ json: { summary: null } });
    }
    if (url.includes("/api/timetable/today")) {
      return route.fulfill({
        json: {
          day: "Monday",
          date: "2026-12-18",
          slots: [
            {
              period: "P1",
              time: "07:10-08:00",
              course_code: "25CS3112E",
              course_name: "DLAC",
              room: "H-005",
              kind: "Lecture",
              overridden: false,
            },
          ],
        },
      });
    }
    return route.fulfill({ json: {} });
  });
}

test.describe("ChatLens UI E2E & WCAG 2.1 Accessibility", () => {
  test("desktop WelcomePage passes WCAG 2.1 AA and has zero runtime console errors", async ({ page }) => {
    const errors: string[] = [];
    page.on("pageerror", (err) => errors.push(err.message));
    await mockApi(page);

    await page.goto("/");
    await expect(page.getByRole("heading", { name: "Welcome to ChatLens" })).toBeVisible();

    const results = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa"]).analyze();
    expect(results.violations).toEqual([]);
    expect(errors).toEqual([]);
  });

  test("mobile 390x844 dvh viewport shows Import CTA without horizontal overflow or Axe violations", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await mockApi(page);

    await page.goto("/");
    await expect(page.getByRole("button", { name: "Import Chat Data" })).toBeVisible();

    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth > window.innerWidth,
    );
    expect(overflow).toBe(false);

    const results = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa"]).analyze();
    expect(results.violations).toEqual([]);
  });

  test("modals use native <dialog> showModal(), Esc dismiss, role=tablist, and pass Axe AA", async ({
    page,
  }) => {
    await mockApi(page);
    await page.goto("/");

    // Timetable native <dialog> + Esc dismiss
    await page.getByRole("button", { name: "Open weekly timetable" }).click();
    const dialog = page.locator("dialog[open]");
    await expect(dialog).toBeVisible();
    let results = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa"]).analyze();
    expect(results.violations).toEqual([]);

    await page.keyboard.press("Escape");
    await expect(dialog).toBeHidden();

    // ImportModal role=tablist + Close button
    await page.getByRole("button", { name: "Import Chat Data" }).click();
    await expect(dialog).toBeVisible();
    const tablist = dialog.getByRole("tablist");
    await expect(tablist).toBeVisible();
    const telegramTab = tablist.getByRole("tab", { name: /Telegram/i });
    await telegramTab.click();
    await expect(telegramTab).toHaveAttribute("aria-selected", "true");

    results = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa"]).analyze();
    expect(results.violations).toEqual([]);

    await dialog.getByRole("button", { name: "Close dialog" }).click();
    await expect(dialog).toBeHidden();
  });
});
