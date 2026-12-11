// Collapsible tree shared by the browse page and the per-doc heading outline.
(function () {
  var tree = document.querySelector(".tree");
  if (!tree) return;
  var nodes = Array.prototype.slice.call(tree.querySelectorAll(".node"));
  function apply() {
    var hideBelow = null; // level of the nearest collapsed ancestor
    nodes.forEach(function (node) {
      var lvl = +node.dataset.level;
      if (hideBelow !== null && lvl > hideBelow) { node.hidden = true; return; }
      hideBelow = null;
      node.hidden = false;
      var b = node.querySelector(".tog");
      if (b && b.getAttribute("aria-expanded") === "false") hideBelow = lvl;
    });
  }
  function setAll(open) {
    tree.querySelectorAll(".tog").forEach(function (b) {
      b.setAttribute("aria-expanded", open ? "true" : "false");
      b.textContent = open ? "▼" : "►";
    });
    apply();
  }
  var ex = document.getElementById("expand-all"), co = document.getElementById("collapse-all");
  if (ex) ex.addEventListener("click", function () { setAll(true); });
  if (co) co.addEventListener("click", function () { setAll(false); });
  tree.addEventListener("click", function (e) {
    var b = e.target.closest(".tog");
    if (!b) return;
    var open = b.getAttribute("aria-expanded") === "true";
    b.setAttribute("aria-expanded", open ? "false" : "true");
    b.textContent = open ? "►" : "▼";
    apply();
  });
})();
