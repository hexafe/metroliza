"""Embedded in both offline dashboards, alongside the selection and styling code."""

RECIPE_RUNTIME_JS = """
      const visualStatus = (message) => {
        const status = document.getElementById('dashboard-visual-status');
        if (status) {
          status.hidden = !message;
          status.textContent = message;
        }
      };

      let comparingSavedChart = false;
      const setDashboardComparison = (enabled) => {
        comparingSavedChart = Boolean(enabled);
        const button = document.getElementById('dashboard-visual-compare');
        const details = document.getElementById('dashboard-comparison-scope');
        if (button) button.setAttribute('aria-pressed', String(comparingSavedChart));
        if (details) details.hidden = !comparingSavedChart;
        if (typeof refreshPlotlyCharts === 'function') scheduleVisualRefresh();
      };

      const recipeDisplay = (state) => {
        const theme = document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light';
        return recipeConfig.displayStyles[theme][state.recipe];
      };

      const themedRecipe = (state, settings) => {
        const display = recipeDisplay(state);
        if (!display) return settings;
        const series = settings.series;
        series.palette = display.palette.slice();
        series.always_distinguish = true;
        series.marker_opacity = 1;
        settings.stat_lines.global_color = display.stat;
        settings.stat_lines.opacity = 1;
        series.comparison_focus.opacity = {default: display.opacity};
        series.population_baseline.color = display.population;
        series.population_baseline.opacity = {default: display.populationOpacity};
        Object.entries(settings.reference_lines).forEach(([key, line]) => {
          line.color = key === 'nominal' ? display.nominal : display.limit;
        });
        return settings;
      };

      // Resolve before dropping the recipe id. Only the editable copy becomes
      // fixed; the built-in recipe must still follow subsequent theme changes.
      const materializeRecipe = (state) => {
        if (state.preset === 'auto' || !recipeDisplay(state)) return state;
        const {series, stat_lines, reference_lines} = lowLevelVisualSettings(state);
        return {
          ...state,
          palette: series.palette, palette_mode: 'fixed', palette_preset: 'custom',
          distinguish: series.always_distinguish ? 'always' : state.distinguish,
          population_baseline: series.population_baseline,
          comparison_focus: series.comparison_focus,
          marker_opacity: series.marker_opacity,
          stat_lines: {...state.stat_lines, global_color: stat_lines.global_color,
                       opacity: stat_lines.opacity},
          reference_lines,
        };
      };

      const bindSnapshotMark = (mark, traces) => {
        // Curve numbers follow draw order. Resolve a unique series and record
        // in the source chart instead of trusting stored coordinates or hover data.
        const index = mark.pointNumber;
        const key = normalizeLabelKey(mark.label);
        const matches = traces.filter(trace => {
          if (!trace || !key || index < 0 || isStaticImageLayerProxyTrace(trace)) return false;
          const legend = trace.meta && trace.meta.metroliza_legend_label;
          return (normalizeLabelKey(trace.name) === key || normalizeLabelKey(legend) === key)
            && (trace.xaxis || 'x') === (mark.xaxis || 'x')
            && (trace.yaxis || 'y') === (mark.yaxis || 'y')
            && Array.isArray(trace.x) && Array.isArray(trace.y)
            && trace.x[index] === mark.x && trace.y[index] === mark.y;
        });
        if (matches.length !== 1) {
          visualStatus('A saved point could not be matched to this snapshot and was ignored.');
          return null;
        }
        const trace = matches[0];
        return {...mark, curveNumber: traces.indexOf(trace),
                customdata: tracePointValue(trace, 'customdata', index, undefined)};
      };

      const recipeStateError = (state) => {
        if (!recipeConfig.recipeIds.includes(state.recipe)) return 'unsupported visual recipe';
        const block = value => value && typeof value === 'object' && !Array.isArray(value);
        if (!Array.isArray(state.palette) || !state.palette.length ||
            ![state.comparison_focus, state.population_baseline, state.stat_lines,
              state.reference_lines].every(block)) return 'incomplete visual recipe';
        if (!['lsl', 'usl', 'nominal'].every(key => block(state.reference_lines[key]))) {
          return 'incomplete reference lines';
        }
        return '';
      };

      const recipeCompatibilityError = (spec) => {
        if (!Array.isArray(spec.data) || !spec.data.length) return 'missing chart data';
        if (spec.metadata && spec.metadata.dashboard_visual_fallback) {
          return spec.metadata.dashboard_visual_fallback;
        }
        if (spec.data.some(trace => !trace || typeof trace !== 'object')) return 'invalid trace';
        const family = chartKindForSpec(spec);
        const types = recipeConfig.traceTypes[family];
        const seen = new Set();
        for (const trace of spec.data) {
          if (isStaticImageLayerProxyTrace(trace) || isMetrolizaPointOverlayTrace(trace)) continue;
          const type = String(trace.type || 'scatter').toLowerCase();
          if (!Array.isArray(types) || !types.includes(type)) return 'unsupported chart or trace type';
          if (family.includes('histogram') && traceHasMarkers(trace)) return 'incompatible histogram trace';
          const x = Array.isArray(trace.x) ? trace.x.length : 0;
          const y = Array.isArray(trace.y) ? trace.y.length : 0;
          if (['box', 'violin', 'histogram'].includes(type)) {
            if (!x && !y) return 'missing distribution values';
          } else if (!x || x !== y) return 'missing or unequal point coordinates';
          const key = normalizeLabelKey(trace.name);
          if (!key) return 'missing series label';
          if (traceHasMarkers(trace) || ['bar', 'histogram', 'box', 'violin'].includes(type)) {
            if (seen.has(key)) return 'ambiguous series label';
            seen.add(key);
          }
        }
        return '';
      };
"""
