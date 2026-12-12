"""Point indexing, match selection, and result presentation for Plotly dashboards."""


# The controls renderer embeds this in the shared visual runtime scope, where chart
# identity, point-mark state, and chart refresh are available to both search UIs.
POINT_SEARCH_RUNTIME_JS = """\
      const pointSearchValueStrings = (value, depth = 0) => {
        if (value === undefined || value === null || depth > 2) return [];
        if (Array.isArray(value)) {
          return value.flatMap((item) => pointSearchValueStrings(item, depth + 1));
        }
        if (typeof value === 'object') {
          const parts = [];
          Object.entries(value).forEach(([key, nested]) => {
            parts.push(String(key));
            parts.push(...pointSearchValueStrings(nested, depth + 1));
          });
          return parts;
        }
        const text = String(value).trim();
        return text ? [text] : [];
      };

      const pointSearchTraceLength = (trace) => {
        const lengths = ['x', 'y', 'ids', 'text', 'hovertext', 'customdata']
          .map((field) => Array.isArray(trace && trace[field]) ? trace[field].length : 0);
        return Math.max(...lengths, 0);
      };

      const pointSearchValueAt = (trace, field, pointNumber) => {
        const values = trace && trace[field];
        if (Array.isArray(values)) return values[pointNumber];
        if (values !== undefined && field !== 'x' && field !== 'y') return values;
        return undefined;
      };

      const pointSearchEntryForTracePoint = (container, trace, curveNumber, pointNumber) => {
        const x = pointSearchValueAt(trace, 'x', pointNumber);
        const y = pointSearchValueAt(trace, 'y', pointNumber);
        if (x === undefined || y === undefined) return null;
        const chartKey = dashboardChartKeyForContainer(container);
        const chartLabel = String(container.getAttribute('aria-label') || chartKey || 'Chart');
        const traceName = String(trace.name || `Trace ${curveNumber + 1}`);
        const idValue = pointSearchValueAt(trace, 'ids', pointNumber);
        const textValue = pointSearchValueAt(trace, 'text', pointNumber);
        const hoverTextValue = pointSearchValueAt(trace, 'hovertext', pointNumber);
        const customdata = pointSearchValueAt(trace, 'customdata', pointNumber);
        const point = sanitizePointMark({
          chartKey,
          curveNumber,
          pointNumber,
          x: cloneJsonValue(x),
          y: cloneJsonValue(y),
          color: dashboardPointMarkState && dashboardPointMarkState.activeColor
            ? dashboardPointMarkState.activeColor
            : '#d66e2f',
          label: traceName,
          target: traceName,
          customdata: cloneJsonValue(customdata),
          xaxis: typeof trace.xaxis === 'string' ? trace.xaxis : undefined,
          yaxis: typeof trace.yaxis === 'string' ? trace.yaxis : undefined,
        });
        if (!point) return null;
        const recordFields = [
          ...pointSearchValueStrings(idValue),
          ...pointSearchValueStrings(customdata),
          ...pointSearchValueStrings(textValue),
          ...pointSearchValueStrings(hoverTextValue),
        ];
        const fields = {
          record: recordFields,
          trace: [traceName, chartLabel, chartKey],
          x: pointSearchValueStrings(x),
          y: pointSearchValueStrings(y),
          metadata: recordFields,
        };
        fields.any = [
          ...fields.record,
          ...fields.trace,
          ...fields.x,
          ...fields.y,
          String(pointNumber + 1),
        ];
        const primary = fields.record.find((item) => item) || `${traceName} point ${pointNumber + 1}`;
        return {
          id: point.id,
          chartKey,
          container,
          point,
          fields,
          label: `${primary} - ${traceName}`,
        };
      };

      const buildPointSearchIndex = (chartKey = '') => {
        const requestedChartKey = String(chartKey || '').trim();
        const entries = [];
        document.querySelectorAll('.plotly-chart').forEach((container) => {
          const containerChartKey = dashboardChartKeyForContainer(container);
          if (requestedChartKey && containerChartKey !== requestedChartKey) return;
          const traces = Array.isArray(container.data) ? container.data : [];
          traces.forEach((trace, curveNumber) => {
            if (!trace || typeof trace !== 'object') return;
            if (isStaticImageLayerProxyTrace(trace)) return;
            if (isMetrolizaPointOverlayTrace(trace)) return;
            const length = pointSearchTraceLength(trace);
            for (let pointNumber = 0; pointNumber < length; pointNumber += 1) {
              const entry = pointSearchEntryForTracePoint(container, trace, curveNumber, pointNumber);
              if (entry) entries.push(entry);
            }
          });
        });
        return entries;
      };

      const pointSearchControls = (root = null) => {
        if (root && typeof root.querySelector === 'function') {
          return {
            query: root.querySelector('[data-dashboard-point-search-input]'),
            scope: root.querySelector('[data-dashboard-point-search-scope]'),
            count: root.querySelector('[data-dashboard-point-search-count]'),
            previous: root.querySelector('[data-dashboard-point-search-prev]'),
            next: root.querySelector('[data-dashboard-point-search-next]'),
            results: root.querySelector('[data-dashboard-point-search-results]'),
          };
        }
        return {
          query: document.getElementById('dashboard-visual-point-search'),
          scope: document.getElementById('dashboard-visual-point-search-scope'),
          count: document.getElementById('dashboard-visual-point-search-count'),
          previous: document.getElementById('dashboard-visual-point-search-prev'),
          next: document.getElementById('dashboard-visual-point-search-next'),
          results: document.getElementById('dashboard-visual-point-search-results'),
        };
      };

      const pointSearchTextMatches = (entry, query, scope) => {
        if (!query) return false;
        const fields = entry.fields[scope] || entry.fields.any || [];
        return fields.some((value) => String(value).toLowerCase().includes(query));
      };

      const syncPointSearchDefaultScope = (root = null, chartKey = '') => {
        const controls = pointSearchControls(root);
        if (!controls.scope || controls.scope.dataset.userChosen === '1') return;
        const hasRecordMetadata = buildPointSearchIndex(chartKey).some((entry) => (
          Array.isArray(entry.fields.record) && entry.fields.record.length > 0
        ));
        controls.scope.value = hasRecordMetadata ? 'record' : 'any';
      };

      const renderPointSearchResults = (controls = pointSearchControls()) => {
        const count = dashboardPointSearchMatches.length;
        if (controls.count) {
          if (!count) controls.count.textContent = '0 matches';
          else controls.count.textContent = `${dashboardPointSearchIndex + 1} of ${count}`;
        }
        if (controls.previous) controls.previous.disabled = count === 0;
        if (controls.next) controls.next.disabled = count === 0;
        if (!controls.results) return;
        const restoreResultFocus = controls.results.contains(document.activeElement);
        controls.results.innerHTML = '';
        dashboardPointSearchMatches.slice(0, 50).forEach((entry, index) => {
          const item = document.createElement('li');
          const button = document.createElement('button');
          button.type = 'button';
          const current = index === dashboardPointSearchIndex;
          button.textContent = current ? `Selected: ${entry.label}` : entry.label;
          button.setAttribute('aria-current', current ? 'true' : 'false');
          button.title = entry.label;
          button.dataset.searchResultIndex = String(index);
          if (index === dashboardPointSearchIndex) button.dataset.active = '1';
          button.addEventListener('click', () => selectPointSearchMatch(index, { scroll: true }));
          item.appendChild(button);
          controls.results.appendChild(item);
        });
        if (restoreResultFocus) {
          (controls.results.querySelector('[aria-current="true"]') || controls.results).focus();
        }
      };

      const refreshPointSearch = ({ selectFirst = true, scroll = false, root = null, chartKey = '' } = {}) => {
        const controls = pointSearchControls(root);
        const query = String((controls.query && controls.query.value) || '').trim().toLowerCase();
        const scope = String((controls.scope && controls.scope.value) || 'record');
        dashboardPointSearchMatches = query
          ? buildPointSearchIndex(chartKey).filter((entry) => pointSearchTextMatches(entry, query, scope))
          : [];
        dashboardPointSearchIndex = dashboardPointSearchMatches.length && selectFirst ? 0 : -1;
        dashboardPointSearchSelectedId = '';
        renderPointSearchResults(controls);
        if (dashboardPointSearchIndex >= 0) {
          selectPointSearchMatch(dashboardPointSearchIndex, { scroll, root });
        } else if (typeof refreshPlotlyCharts === 'function') {
          scheduleVisualRefresh();
        }
        syncInlinePointControls();
      };

      const selectPointSearchMatch = (index, { scroll = true, root = null } = {}) => {
        const count = dashboardPointSearchMatches.length;
        if (!count) {
          dashboardPointSearchIndex = -1;
          renderPointSearchResults(pointSearchControls(root));
          return;
        }
        dashboardPointSearchIndex = ((index % count) + count) % count;
        const entry = dashboardPointSearchMatches[dashboardPointSearchIndex];
        dashboardVisualSelectedPoint = entry.point;
        dashboardPointSearchSelectedId = entry.point.id;
        syncPointMarkControls();
        renderPointSearchResults(pointSearchControls(root));
        syncInlinePointControls();
        const settingsOpen = document.getElementById('dashboard-visual-dialog')?.hasAttribute('open');
        if (scroll && !settingsOpen && entry.container && typeof entry.container.scrollIntoView === 'function') {
          entry.container.setAttribute('tabindex', '-1');
          const reduced = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
          entry.container.scrollIntoView({ block: 'center', behavior: reduced ? 'auto' : 'smooth' });
          if (typeof entry.container.focus === 'function') {
            entry.container.focus({ preventScroll: true });
          }
        }
        if (typeof refreshPlotlyCharts === 'function') scheduleVisualRefresh();
      };

      const movePointSearch = (delta, { root = null, chartKey = '', scroll = true } = {}) => {
        const requestedChartKey = String(chartKey || '').trim();
        const matchesCurrentChart = !requestedChartKey
          || dashboardPointSearchMatches.every((entry) => entry.chartKey === requestedChartKey);
        if (!dashboardPointSearchMatches.length || !matchesCurrentChart) {
          refreshPointSearch({ selectFirst: true, scroll, root, chartKey: requestedChartKey });
          return;
        }
        selectPointSearchMatch(dashboardPointSearchIndex + delta, { scroll, root });
      };
"""
