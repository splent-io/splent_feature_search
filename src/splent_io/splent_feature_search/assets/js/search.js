/* Search, made immediate.
 *
 * Everything this file does, the page already does without it. The form is
 * a plain GET that renders its results server side, so the job here is to
 * spare a reader the round trip, not to take over the page: if this script
 * never loads, or a browser is missing something it needs, the form is
 * left exactly as it was found and submits normally.
 *
 * Two rules govern the rest. Nothing is ever written with innerHTML, so a
 * title holding a stray angle bracket is a title and never markup; results
 * are built as elements and filled with textContent. And a request that is
 * no longer the answer to what is in the box is aborted rather than raced,
 * because the slower of two requests arriving last would leave the reader
 * looking at the results of a word they finished typing over.
 *
 * Every string a reader sees comes from the form's data attributes, put
 * there by the template through gettext. There are no sentences in here.
 */

(function () {
    "use strict";

    // How long a pause counts as having stopped typing. Long enough not to
    // ask the server about every keystroke, short enough that it still
    // feels like the page is keeping up.
    var DEBOUNCE_MS = 250;

    var form = document.querySelector("[data-search-form]");
    if (!form) {
        return;
    }

    var input = form.querySelector("[data-search-input]");
    var status = document.querySelector("[data-search-status]");
    var note = document.querySelector("[data-search-note]");
    var results = document.querySelector("[data-search-results]");
    var endpoint = form.getAttribute("data-search-endpoint");

    if (!input || !results || !status || !endpoint) {
        return;
    }
    // Older browsers keep the page they already have, which works.
    if (typeof window.fetch !== "function" || typeof window.AbortController !== "function") {
        return;
    }

    var minChars = parseInt(form.getAttribute("data-search-min-chars"), 10);
    if (isNaN(minChars) || minChars < 0) {
        minChars = 0;
    }

    var text = {
        prompt: form.getAttribute("data-text-prompt") || "",
        short: form.getAttribute("data-text-short") || "",
        searching: form.getAttribute("data-text-searching") || "",
        count: form.getAttribute("data-text-count") || "",
        empty: form.getAttribute("data-text-empty") || "",
        error: form.getAttribute("data-text-error") || "",
        fallback: form.getAttribute("data-text-fallback") || "",
        none: form.getAttribute("data-text-none") || ""
    };

    var pending = null;      // the AbortController of the request in flight
    var timer = null;        // the debounce timer
    var lastTerm = input.value.trim();

    function fill(template, values) {
        var out = template;
        Object.keys(values).forEach(function (key) {
            out = out.split("%(" + key + ")s").join(values[key]);
        });
        return out;
    }

    function setText(element, value) {
        if (element) {
            element.textContent = value;
        }
    }

    function clear(element) {
        while (element.firstChild) {
            element.removeChild(element.firstChild);
        }
    }

    /* One result: a link, and the snippet the owning feature wrote for it.
     * Both are set as text, never parsed. */
    function renderResult(result) {
        var item = document.createElement("li");
        item.className = "search-result";

        var link = document.createElement("a");
        link.className = "search-result__title";
        link.setAttribute("href", result.url);
        link.textContent = result.title;
        item.appendChild(link);

        if (result.snippet) {
            var snippet = document.createElement("p");
            snippet.className = "search-result__snippet";
            snippet.textContent = result.snippet;
            item.appendChild(snippet);
        }
        return item;
    }

    function renderGroup(group) {
        var section = document.createElement("section");
        section.className = "search-group";

        var heading = document.createElement("h2");
        heading.className = "search-group__title";
        heading.textContent = group.label;
        section.appendChild(heading);

        var list = document.createElement("ul");
        list.className = "search-group__list";
        (group.results || []).forEach(function (result) {
            if (result && result.url && result.title) {
                list.appendChild(renderResult(result));
            }
        });
        section.appendChild(list);
        return section;
    }

    function render(answer) {
        clear(results);
        (answer.groups || []).forEach(function (group) {
            results.appendChild(renderGroup(group));
        });

        if (answer.total > 0) {
            setText(status, fill(text.count, { count: answer.total }));
        } else {
            setText(status, fill(text.empty, { term: answer.query }));
        }

        if (answer.engine === "fallback") {
            setText(note, text.fallback);
        } else if (answer.engine === "none") {
            setText(note, text.none);
        } else {
            setText(note, "");
        }
    }

    /* Keep the address bar showing the search that is on screen, so the
     * page stays the shareable thing it was before this script ran. */
    function remember(term) {
        if (!window.history || typeof window.history.replaceState !== "function") {
            return;
        }
        var url = form.getAttribute("action") || window.location.pathname;
        if (term) {
            url += "?q=" + encodeURIComponent(term);
        }
        window.history.replaceState(null, "", url);
    }

    function idle(term) {
        if (pending) {
            pending.abort();
            pending = null;
        }
        clear(results);
        results.removeAttribute("aria-busy");
        setText(note, "");
        setText(status, term ? text.short : text.prompt);
        remember(term);
    }

    function run(term) {
        if (pending) {
            pending.abort();
        }
        var controller = new window.AbortController();
        pending = controller;

        results.setAttribute("aria-busy", "true");
        setText(status, text.searching);
        remember(term);

        window.fetch(endpoint + "?q=" + encodeURIComponent(term), {
            signal: controller.signal,
            credentials: "same-origin",
            headers: { "Accept": "application/json" }
        }).then(function (response) {
            if (!response.ok) {
                throw new Error("search answered " + response.status);
            }
            return response.json();
        }).then(function (answer) {
            if (controller !== pending) {
                return;
            }
            pending = null;
            results.removeAttribute("aria-busy");
            render(answer);
        }).catch(function (error) {
            // An abort is this script's own doing and never a message.
            if (error && error.name === "AbortError") {
                return;
            }
            if (controller !== pending) {
                return;
            }
            pending = null;
            results.removeAttribute("aria-busy");
            // The results already on screen are left alone: they answered
            // something, which is more than an empty page would.
            setText(status, text.error);
        });
    }

    function search(term, immediately) {
        if (timer) {
            window.clearTimeout(timer);
            timer = null;
        }
        if (term.length < minChars) {
            lastTerm = term;
            idle(term);
            return;
        }
        if (!immediately && term === lastTerm) {
            return;
        }
        lastTerm = term;
        if (immediately) {
            run(term);
            return;
        }
        timer = window.setTimeout(function () {
            timer = null;
            run(term);
        }, DEBOUNCE_MS);
    }

    input.addEventListener("input", function () {
        search(input.value.trim(), false);
    });

    // Enter still means "search now", it just no longer costs a page load.
    form.addEventListener("submit", function (event) {
        event.preventDefault();
        search(input.value.trim(), true);
    });

    // Escape empties the box, the way a search box is expected to behave,
    // and leaves the focus where it is so the next keystroke lands in it.
    input.addEventListener("keydown", function (event) {
        if (event.key === "Escape" && input.value !== "") {
            event.preventDefault();
            input.value = "";
            search("", true);
        }
    });
}());
