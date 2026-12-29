/**
 * Hermes Advisor — Dashboard Plugin
 *
 * Live provider/model picker for the advisor reviewer. Lists only providers
 * Hermes can use right now (authenticated / configured) and the live model
 * catalog of the selected provider, via the plugin backend at
 * /api/plugins/hermes-advisor/. Plain IIFE, no build step, uses
 * window.__HERMES_PLUGIN_SDK__ for React + shadcn primitives.
 */
(function () {
  "use strict";

  var SDK = window.__HERMES_PLUGIN_SDK__;
  if (!SDK) return;

  var React = SDK.React;
  var h = React.createElement;
  var Card = SDK.components.Card;
  var CardContent = SDK.components.CardContent;
  var Button = SDK.components.Button;
  var Label = SDK.components.Label;
  var Select = SDK.components.Select;
  var SelectOption = SDK.components.SelectOption;
  var useState = SDK.hooks.useState;
  var useEffect = SDK.hooks.useEffect;
  var useCallback = SDK.hooks.useCallback;

  var API = "/api/plugins/hermes-advisor";

  function selectChangeHandler(setter) {
    return {
      onValueChange: function (v) { setter(v == null ? "" : v); },
      onChange: function (e) {
        var v = e && e.target ? e.target.value : e;
        setter(v == null ? "" : v);
      },
    };
  }

  function AdvisorPage() {
    var state = useState(null);
    var saved = state[0];
    var setSaved = state[1];
    var providersState = useState([]);
    var providers = providersState[0];
    var setProviders = providersState[1];
    var providerState = useState("");
    var provider = providerState[0];
    var setProvider = providerState[1];
    var modelsState = useState([]);
    var models = modelsState[0];
    var setModels = modelsState[1];
    var modelState = useState("");
    var model = modelState[0];
    var setModel = modelState[1];
    var loadingState = useState(true);
    var loading = loadingState[0];
    var setLoading = loadingState[1];
    var modelsLoadingState = useState(false);
    var modelsLoading = modelsLoadingState[0];
    var setModelsLoading = modelsLoadingState[1];
    var savingState = useState(false);
    var saving = savingState[0];
    var setSaving = savingState[1];
    var statusState = useState("");
    var status = statusState[0];
    var setStatus = statusState[1];
    var promptState = useState("");
    var prompt = promptState[0];
    var setPrompt = promptState[1];
    var promptDefaultState = useState("");
    var promptDefault = promptDefaultState[0];
    var setPromptDefault = promptDefaultState[1];
    var promptStatusState = useState("");
    var promptStatus = promptStatusState[0];
    var setPromptStatus = promptStatusState[1];

    function loadModels(slug, savedModel) {
      if (!slug) {
        setModels([]);
        setModel("");
        return;
      }
      setModelsLoading(true);
      fetch(API + "/providers/" + encodeURIComponent(slug) + "/models")
        .then(function (r) { return r.json().then(function (body) { return { ok: r.ok, body: body }; }); })
        .then(function (res) {
          if (res.ok && Array.isArray(res.body.models)) {
            setModels(res.body.models);
            setModel(savedModel && res.body.models.indexOf(savedModel) >= 0 ? savedModel : "");
          } else {
            setModels([]);
            setModel("");
            setStatus("Could not load models for " + slug + ".");
          }
        })
        .catch(function () {
          setModels([]);
          setModel("");
          setStatus("Could not load models for " + slug + ".");
        })
        .then(function () { setModelsLoading(false); });
    }

    var loadAll = useCallback(function () {
      setLoading(true);
      Promise.all([
        fetch(API + "/settings").then(function (r) { return r.json(); }),
        fetch(API + "/providers").then(function (r) { return r.json(); }),
        fetch(API + "/prompt").then(function (r) { return r.json(); }),
      ]).then(function (results) {
        var settings = results[0] || {};
        var list = Array.isArray(results[1]) ? results[1] : [];
        var promptData = results[2] || {};
        setSaved(settings);
        setProviders(list);
        setPrompt(promptData.effective || "");
        setPromptDefault(promptData.default || "");
        if (settings.provider) {
          setProvider(settings.provider);
          loadModels(settings.provider, settings.model || "");
        }
      }).catch(function () {
        setStatus("Could not load providers. Is the plugin enabled?");
      }).then(function () { setLoading(false); });
      // eslint-disable-next-line react-hooks/exhaustive-deps
    }, []);

    useEffect(function () { loadAll(); }, [loadAll]);

    function onProviderChange(slug) {
      setProvider(slug);
      setStatus("");
      loadModels(slug, "");
    }

    function onSave() {
      if (provider && !model) {
        setStatus("Pick a model first.");
        return;
      }
      setSaving(true);
      setStatus("");
      fetch(API + "/settings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ provider: provider, model: model }),
      }).then(function (r) {
        return r.json().then(function (body) { return { ok: r.ok, body: body }; });
      }).then(function (res) {
        if (res.ok) {
          setSaved({ provider: provider, model: model });
          setStatus(provider
            ? "Saved. The advisor will use " + model + " via " + provider + " from the next plugin load."
            : "Saved. The advisor follows the main runtime.");
        } else {
          setStatus("Save failed: " + (res.body.detail || "unknown error"));
        }
      }).catch(function () {
        setStatus("Save failed: network error.");
      }).then(function () { setSaving(false); });
    }

    function onSavePrompt() {
      fetch(API + "/prompt", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ prompt: prompt }),
      }).then(function (r) {
        return r.json().then(function (body) { return { ok: r.ok, body: body }; });
      }).then(function (res) {
        if (res.ok) {
          setPromptStatus(prompt.trim() === "" || prompt.trim() === promptDefault
            ? "Saved. The advisor uses the ADVISOR.md default."
            : "Saved. Takes effect on the next plugin load.");
        } else {
          setPromptStatus("Save failed: " + (res.body.detail || "unknown error"));
        }
      }).catch(function () {
        setPromptStatus("Save failed: network error.");
      });
    }
    var savedNotListed = saved && saved.provider &&
      providers.every(function (p) { return p.id !== saved.provider; });

    return h(Card, { className: "p-4" },
      h(CardContent, { className: "flex flex-col gap-4" },
        h("h2", null, "Advisor model"),
        h("p", { className: "text-sm opacity-70" },
          "Providers and models below are live: only providers Hermes can use right now, with the model catalog of the selected provider."),
        loading
          ? h("p", null, "Loading providers...")
          : h("div", { className: "flex flex-col gap-3" },
              h("div", { className: "flex flex-col gap-1" },
                h(Label, null, "Provider"),
                h(Select, Object.assign({
                  value: provider,
                  disabled: providers.length === 0,
                }, selectChangeHandler(onProviderChange)),
                  h(SelectOption, { value: "" }, "Follow main runtime"),
                  savedNotListed
                    ? h(SelectOption, { key: "saved-" + saved.provider, value: saved.provider },
                        saved.provider + " (saved, not currently available)")
                    : null,
                  providers.map(function (p) {
                    return h(SelectOption, { key: p.id, value: p.id },
                      p.label + " (" + p.id + ")" + (p.model_count ? " - " + p.model_count + " models" : ""));
                  })
                )
              ),
              provider
                ? h("div", { className: "flex flex-col gap-1" },
                    h(Label, null, "Model"),
                    modelsLoading
                      ? h("p", { className: "text-sm opacity-70" }, "Loading models...")
                      : models.length === 0
                        ? h("p", { className: "text-sm opacity-70" }, "No live models for this provider.")
                        : h(Select, Object.assign({
                            value: model,
                          }, selectChangeHandler(setModel)),
                            h(SelectOption, { value: "" }, "Select a model"),
                            models.map(function (m) {
                              return h(SelectOption, { key: m, value: m }, m);
                            })
                          )
                  )
                : h("p", { className: "text-sm opacity-70" },
                    "Empty provider and model follow the main runtime provider and model."),
              h("div", { className: "flex items-center gap-2" },
                h(Button, {
                  onClick: onSave,
                  disabled: saving || (!provider && !model && saved && !saved.provider && !saved.model) ||
                    (provider && !model),
                }, saving ? "Saving..." : "Save"),
                h(Button, { variant: "outline", onClick: loadAll }, "Refresh providers")
              ),
              status ? h("p", { className: "text-sm" }, status) : null,
              h("div", { className: "flex flex-col gap-1" },
                h("h3", null, "Advisor prompt"),
                h("p", { className: "text-sm opacity-70" },
                  "System prompt for the advisor review. Empty (or identical to the default) uses ADVISOR.md."),
                h("textarea", {
                  value: prompt,
                  onChange: function (e) { setPrompt(e.target.value); },
                  rows: 12,
                  className: "w-full font-mono text-sm",
                  style: { minHeight: "240px" },
                }),
                h("div", { className: "flex items-center gap-2" },
                  h(Button, { onClick: onSavePrompt }, "Save prompt"),
                  h(Button, { variant: "outline", onClick: function () { setPrompt(promptDefault); } }, "Reset to default")
                ),
                promptStatus ? h("p", { className: "text-sm" }, promptStatus) : null
              )
            )
      )
    );
  }

  if (window.__HERMES_PLUGINS__ && typeof window.__HERMES_PLUGINS__.register === "function") {
    window.__HERMES_PLUGINS__.register("hermes-advisor", AdvisorPage);
  }
})();
