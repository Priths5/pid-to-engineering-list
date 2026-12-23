import { home } from "./home.js";
import { review } from "./review.js";
import { $, h, toast } from "./util.js";

let leave = null;

async function route() {
  leave?.();
  leave = null;
  const root = $("#app");
  const m = location.hash.match(/^#\/run\/([A-Za-z0-9_-]+)$/);
  try {
    leave = m ? await review(root, m[1]) : await home(root);
  } catch (e) {
    root.replaceChildren(h("main", { class: "home" }, h("h1", {}, "This page could not be opened"),
      h("p", {}, e.message), h("p", {}, h("a", { href: "#/" }, "Back to all drawings"))));
    document.title = "P&ID lists";
    toast(e.message, "error");
  }
}
addEventListener("hashchange", route);
route();
