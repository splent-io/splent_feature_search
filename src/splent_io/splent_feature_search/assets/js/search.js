/* Search, made immediate.
 *
 * Everything this file does, the pages already do without it. Both boxes
 * are plain GET forms whose results are rendered server side, so the job
 * here is to spare a reader the round trip, not to take over: if this
 * script never loads, or a browser is missing something it needs, the forms
 * are left exactly as they were found and submit normally.
 *
 * There are two of them, and they are not the same thing. The box in the
 * header answers into a panel underneath itself, which is a glance at what
 * a term finds and a way into the page. The form on the search page
 * rewrites that page in place. They share the plumbing below and nothing
 * else, and they are wired separately because both exist at once on the
 * search page.
 *
 * Three rules govern the rest. Nothing is ever written with innerHTML, so a
 * title holding a stray angle bracket is a title and never markup; results
 * are built as elements and filled with textContent. A request that is no
 * longer the answer to what is in the box is aborted rather than raced,
 * because the slower of two requests arriving last would leave the reader
 * looking at the results of a word they finished typing over. And the scope
 * is sent on every request once a selector exists, empty string included:
 * leaving it out does not mean everywhere, it means "wherever the reader
 * is", which is the server's default and the opposite of what somebody who
 * just picked everything asked for.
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

    // How many results the header panel shows before it stops and offers
    // the whole page instead. A panel is a glance, not a reading list.
    var PANEL_RESULTS = 8;

    // Older browsers keep the pages they already have, which work.
    if (typeof window.fetch !== "function" || typeof window.AbortController !== "function") {
        return;
    }

    // ── Shared plumbing ──────────────────────────────────────────────────

    function readTexts(form) {
        return {
            prompt: form.getAttribute("data-text-prompt") || "",
            short: form.getAttribute("data-text-short") || "",
            searching: form.getAttribute("data-text-searching") || "",
            count: form.getAttribute("data-text-count") || "",
            empty: form.getAttribute("data-text-empty") || "",
            error: form.getAttribute("data-text-error") || "",
            fallback: form.getAttribute("data-text-fallback") || "",
            none: form.getAttribute("data-text-none") || ""
        };
    }

    function readMinChars(form) {
        var minChars = parseInt(form.getAttribute("data-search-min-chars"), 10);
        return isNaN(minChars) || minChars < 0 ? 0 : minChars;
    }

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

    function noteFor(texts, answer) {
        if (answer.engine === "fallback") {
            return texts.fallback;
        }
        if (answer.engine === "none") {
            return texts.none;
        }
        return "";
    }

    function countFor(texts, answer) {
        if (answer.total > 0) {
            return fill(texts.count, { count: answer.total });
        }
        return fill(texts.empty, { term: answer.query });
    }

    /* Where a search points, as an address a reader could share.
     *
     * The scope rides along even when it is empty, for the same reason the
     * requests carry it: an address with no scope in it is an address that
     * means "wherever I happen to be", and the reader has said otherwise. */
    function addressOf(action, term, scope) {
        var url = action;
        var query = [];
        if (term) {
            query.push("q=" + encodeURIComponent(term));
        }
        if (scope !== null) {
            query.push("scope=" + encodeURIComponent(scope));
        }
        return query.length ? url + "?" + query.join("&") : url;
    }

    /* One question in flight at a time, and never an old answer.
     *
     * Holds both the debounce timer and the abort controller because they
     * are cancelled together: a request that has not left yet and one that
     * has are the same stale answer from the reader's side. */
    function Asker(endpoint) {
        this.endpoint = endpoint;
        this.pending = null;
        this.timer = null;
    }

    Asker.prototype.stop = function () {
        if (this.timer) {
            window.clearTimeout(this.timer);
            this.timer = null;
        }
        if (this.pending) {
            this.pending.abort();
            this.pending = null;
        }
    };

    Asker.prototype.ask = function (term, scope, delay, onAnswer, onFailure) {
        var self = this;
        this.stop();

        var go = function () {
            var controller = new window.AbortController();
            self.pending = controller;
            window.fetch(addressOf(self.endpoint, term, scope), {
                signal: controller.signal,
                credentials: "same-origin",
                headers: { "Accept": "application/json" }
            }).then(function (response) {
                if (!response.ok) {
                    throw new Error("search answered " + response.status);
                }
                return response.json();
            }).then(function (answer) {
                if (controller !== self.pending) {
                    return;
                }
                self.pending = null;
                onAnswer(answer);
            }).catch(function (error) {
                // An abort is this script's own doing and never a message.
                if (error && error.name === "AbortError") {
                    return;
                }
                if (controller !== self.pending) {
                    return;
                }
                self.pending = null;
                onFailure();
            });
        };

        if (delay) {
            this.timer = window.setTimeout(function () {
                self.timer = null;
                go();
            }, delay);
        } else {
            go();
        }
    };

    // ── The box in the header ────────────────────────────────────────────

    function enhanceBox(form) {
        var input = form.querySelector("[data-search-input]");
        var picker = form.querySelector("[data-search-scope]");
        var panel = form.querySelector("[data-search-panel]");
        var status = form.querySelector("[data-panel-status]");
        var note = form.querySelector("[data-panel-note]");
        var list = form.querySelector("[data-panel-results]");
        var all = form.querySelector("[data-panel-all]");
        var endpoint = form.getAttribute("data-search-endpoint");
        var action = form.getAttribute("action") || window.location.pathname;

        if (!input || !panel || !status || !list || !endpoint) {
            return;
        }

        var texts = readTexts(form);
        var minChars = readMinChars(form);
        var asker = new Asker(endpoint);
        var options = [];   // the result links currently in the panel
        var active = -1;    // which of them the keyboard is on
        var lastAsked = null;

        function scope() {
            return picker ? picker.value : null;
        }

        function open() {
            panel.hidden = false;
            input.setAttribute("aria-expanded", "true");
        }

        function close() {
            panel.hidden = true;
            input.setAttribute("aria-expanded", "false");
            highlight(-1);
        }

        function highlight(index) {
            if (options[active]) {
                options[active].classList.remove("is-active");
                options[active].removeAttribute("aria-selected");
            }
            active = index;
            if (options[active]) {
                options[active].classList.add("is-active");
                options[active].setAttribute("aria-selected", "true");
                input.setAttribute("aria-activedescendant", options[active].id);
                if (typeof options[active].scrollIntoView === "function") {
                    options[active].scrollIntoView({ block: "nearest" });
                }
            } else {
                input.removeAttribute("aria-activedescendant");
            }
        }

        function move(step) {
            if (!options.length) {
                return;
            }
            var next = active + step;
            if (next < 0) {
                next = options.length - 1;
            } else if (next >= options.length) {
                next = 0;
            }
            highlight(next);
        }

        /* One result: a link, its title and the line of context the owning
         * feature wrote. Both are set as text, never parsed. */
        function renderResult(result, position) {
            var link = document.createElement("a");
            link.className = "search-box__result";
            // The id is what aria-activedescendant points at, so it has to
            // exist and has to be this panel's alone.
            link.id = "search-box-result-" + position;
            link.setAttribute("role", "option");
            link.setAttribute("href", result.url);

            var title = document.createElement("span");
            title.className = "search-box__result-title";
            title.textContent = result.title;
            link.appendChild(title);

            if (result.snippet) {
                var snippet = document.createElement("span");
                snippet.className = "search-box__result-snippet";
                snippet.textContent = result.snippet;
                link.appendChild(snippet);
            }
            return link;
        }

        function renderPanel(answer) {
            clear(list);
            options = [];
            highlight(-1);
            list.removeAttribute("aria-busy");

            var shown = 0;
            (answer.groups || []).forEach(function (group) {
                if (shown >= PANEL_RESULTS) {
                    return;
                }
                var section = document.createElement("div");
                section.className = "search-box__group";
                section.setAttribute("role", "group");
                section.setAttribute("aria-label", group.label || "");

                var heading = document.createElement("p");
                heading.className = "search-box__group-title";
                heading.textContent = group.label || "";
                section.appendChild(heading);

                var before = shown;
                (group.results || []).forEach(function (result) {
                    if (shown >= PANEL_RESULTS || !result || !result.url || !result.title) {
                        return;
                    }
                    var link = renderResult(result, shown);
                    section.appendChild(link);
                    options.push(link);
                    shown += 1;
                });
                if (shown > before) {
                    list.appendChild(section);
                }
            });

            setText(status, countFor(texts, answer));
            setText(note, noteFor(texts, answer));
            if (all) {
                all.setAttribute("href", addressOf(action, answer.query, scope()));
                all.hidden = shown === 0;
            }
            open();
        }

        function reset() {
            asker.stop();
            clear(list);
            options = [];
            lastAsked = null;
            list.removeAttribute("aria-busy");
            setText(status, "");
            setText(note, "");
            if (all) {
                all.hidden = true;
            }
            close();
        }

        function search(immediately) {
            var term = input.value.trim();
            if (term.length < minChars) {
                reset();
                return;
            }
            var asked = term + "\n" + scope();
            if (!immediately && asked === lastAsked) {
                open();
                return;
            }
            lastAsked = asked;
            setText(status, texts.searching);
            list.setAttribute("aria-busy", "true");
            open();
            asker.ask(term, scope(), immediately ? 0 : DEBOUNCE_MS, renderPanel, function () {
                list.removeAttribute("aria-busy");
                // Whatever is on screen answered something a moment ago,
                // which is more than an empty panel would.
                setText(status, texts.error);
            });
        }

        input.addEventListener("input", function () {
            search(false);
        });

        input.addEventListener("focus", function () {
            if (options.length) {
                open();
            }
        });

        if (picker) {
            // Switching where to look is a new question, asked at once:
            // the term is already typed and nobody is mid keystroke.
            picker.addEventListener("change", function () {
                search(true);
            });
        }

        input.addEventListener("keydown", function (event) {
            if (event.key === "ArrowDown" || event.key === "ArrowUp") {
                if (!options.length) {
                    return;
                }
                event.preventDefault();
                open();
                move(event.key === "ArrowDown" ? 1 : -1);
            } else if (event.key === "Escape") {
                // Once to put the panel away, again to empty the box. Both
                // leave the focus where it is, so the next keystroke lands
                // in the box rather than somewhere behind it.
                if (!panel.hidden) {
                    event.preventDefault();
                    close();
                } else if (input.value !== "") {
                    event.preventDefault();
                    input.value = "";
                    reset();
                }
            }
        });

        form.addEventListener("submit", function (event) {
            // Enter on a highlighted result opens it. Enter on the box
            // itself is left alone, so it submits and loads the whole page
            // of results, which is exactly what a reader with no script
            // gets and one less thing that can behave differently.
            if (options[active]) {
                event.preventDefault();
                window.location.assign(options[active].href);
            }
        });

        form.addEventListener("focusout", function (event) {
            // A result link is inside the form, so following one does not
            // close the panel out from under the click that is opening it.
            if (event.relatedTarget && !form.contains(event.relatedTarget)) {
                close();
            }
        });

        document.addEventListener("click", function (event) {
            if (!form.contains(event.target)) {
                close();
            }
        });

        input.setAttribute("aria-expanded", "false");
    }

    // ── The search page ──────────────────────────────────────────────────

    function enhancePage(form) {
        var input = form.querySelector("[data-search-input]");
        var picker = form.querySelector("[data-search-scope]");
        var status = document.querySelector("[data-search-status]");
        var note = document.querySelector("[data-search-note]");
        var results = document.querySelector("[data-search-results]");
        var endpoint = form.getAttribute("data-search-endpoint");
        var action = form.getAttribute("action") || window.location.pathname;

        if (!input || !results || !status || !endpoint) {
            return;
        }

        var texts = readTexts(form);
        var minChars = readMinChars(form);
        var asker = new Asker(endpoint);
        var lastAsked = null;

        function scope() {
            return picker ? picker.value : null;
        }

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
            results.removeAttribute("aria-busy");
            (answer.groups || []).forEach(function (group) {
                results.appendChild(renderGroup(group));
            });
            setText(status, countFor(texts, answer));
            setText(note, noteFor(texts, answer));
        }

        /* Keep the address bar showing the search that is on screen, so the
         * page stays the shareable thing it was before this script ran. */
        function remember(term) {
            if (!window.history || typeof window.history.replaceState !== "function") {
                return;
            }
            window.history.replaceState(null, "", addressOf(action, term, scope()));
        }

        function idle(term) {
            asker.stop();
            clear(results);
            results.removeAttribute("aria-busy");
            setText(note, "");
            setText(status, term ? texts.short : texts.prompt);
            remember(term);
        }

        function search(immediately) {
            var term = input.value.trim();
            if (term.length < minChars) {
                lastAsked = null;
                idle(term);
                return;
            }
            var asked = term + "\n" + scope();
            if (!immediately && asked === lastAsked) {
                return;
            }
            lastAsked = asked;
            results.setAttribute("aria-busy", "true");
            setText(status, texts.searching);
            remember(term);
            asker.ask(term, scope(), immediately ? 0 : DEBOUNCE_MS, render, function () {
                results.removeAttribute("aria-busy");
                // The results already on screen are left alone: they
                // answered something, which is more than an empty page.
                setText(status, texts.error);
            });
        }

        input.addEventListener("input", function () {
            search(false);
        });

        if (picker) {
            picker.addEventListener("change", function () {
                search(true);
            });
        }

        // Enter still means "search now", it just no longer costs a page load.
        form.addEventListener("submit", function (event) {
            event.preventDefault();
            search(true);
        });

        // Escape empties the box, the way a search box is expected to
        // behave, and leaves the focus where it is.
        input.addEventListener("keydown", function (event) {
            if (event.key === "Escape" && input.value !== "") {
                event.preventDefault();
                input.value = "";
                search(true);
            }
        });
    }

    var box = document.querySelector("[data-search-box]");
    if (box) {
        enhanceBox(box);
    }

    var page = document.querySelector("[data-search-form]");
    if (page) {
        enhancePage(page);
    }
}());
