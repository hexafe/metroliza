"""Shared styles for the dashboard theme switch and visual settings dialog."""


DASHBOARD_CONTROLS_CSS = """
    .dashboard-control-bar {
      display: inline-flex;
      align-items: center;
      justify-content: flex-end;
      gap: 10px;
      flex-wrap: wrap;
    }
    .theme-switch {
      display: inline-flex;
      align-items: center;
      gap: 8px;
      flex-wrap: wrap;
      color: var(--muted);
      font-size: 12px;
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: 0.08em;
    }
    .theme-options {
      display: inline-flex;
      gap: 4px;
      padding: 4px;
      border: 1px solid var(--line);
      border-radius: 999px;
      background: var(--detail-panel-bg, rgba(22, 35, 48, 0.04));
    }
    .theme-option {
      appearance: none;
      border: 1px solid transparent;
      background: transparent;
      color: var(--muted);
      border-radius: 999px;
      padding: 7px 10px;
      font-size: 12px;
      font-weight: 700;
      cursor: pointer;
      text-transform: none;
      letter-spacing: 0;
    }
    .theme-option[aria-pressed="true"],
    .visual-color-chip[aria-pressed="true"] {
      text-decoration: underline double;
      text-underline-offset: 3px;
      font-weight: 800;
    }
    .theme-option[data-active="1"] {
      color: var(--ink, var(--text));
      background: var(--accent-soft, rgba(23, 105, 170, 0.12));
      border-color: var(--accent-border, var(--line));
    }
    .visual-settings-trigger,
    .visual-dialog-close,
    .visual-actions button {
      appearance: none;
      border: 1px solid var(--line);
      background: var(--panel-strong, var(--panel));
      color: var(--ink, var(--text));
      border-radius: 999px;
      padding: 10px 13px;
      font-size: 13px;
      font-weight: 700;
      cursor: pointer;
    }
    .visual-settings-trigger:hover,
    .visual-dialog-close:hover,
    .visual-actions button:hover {
      border-color: var(--accent);
      color: var(--accent);
    }
    .visual-settings-trigger:focus-visible,
    .theme-option:focus-visible,
    .visual-dialog-close:focus-visible,
    .visual-actions button:focus-visible,
    .plotly-point-controls button:focus-visible,
    .visual-segmented button:focus-visible,
    .visual-field input:focus-visible,
    .visual-field select:focus-visible,
    .plotly-point-controls input:focus-visible,
    .plotly-point-controls select:focus-visible {
      outline: 3px solid var(--focus-ring, rgba(214, 110, 47, 0.45));
      outline-offset: 2px;
    }
    .visual-dialog {
      width: min(94vw, 760px);
      border: 0;
      border-radius: 12px;
      padding: 0;
      background: transparent;
      color: var(--ink, var(--text));
    }
    .visual-dialog::backdrop {
      background: var(--overlay-bg, rgba(15, 23, 42, 0.74));
    }
    .visual-panel {
      background: var(--panel-strong, var(--panel));
      border: 1px solid var(--line);
      border-radius: 12px;
      box-shadow: var(--shadow, 0 20px 52px rgba(0, 0, 0, 0.24));
      padding: 16px;
    }
    .visual-panel-header {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      margin-bottom: 12px;
    }
    .visual-panel h2 {
      margin: 0;
      font-size: 18px;
      line-height: 1.2;
    }
    .visual-section {
      border-top: 1px solid var(--line);
      padding-top: 12px;
      margin-top: 12px;
    }
    .visual-customize[hidden] {
      display: none;
    }
    .visual-section-title {
      color: var(--muted);
      font-size: 12px;
      font-weight: 800;
      letter-spacing: 0.08em;
      margin-bottom: 8px;
      text-transform: uppercase;
    }
    .visual-segmented {
      display: inline-flex;
      flex-wrap: wrap;
      gap: 6px;
      padding: 4px;
      border: 1px solid var(--line);
      border-radius: 999px;
      background: var(--detail-panel-bg, rgba(22, 35, 48, 0.04));
    }
    .visual-segmented button {
      appearance: none;
      border: 1px solid transparent;
      background: transparent;
      color: var(--muted);
      border-radius: 999px;
      padding: 8px 11px;
      font-size: 13px;
      font-weight: 700;
      cursor: pointer;
    }
    .visual-segmented button[data-active="1"] {
      color: var(--ink, var(--text));
      background: var(--accent-soft, rgba(23, 105, 170, 0.12));
      border-color: var(--accent-border, var(--line));
    }
    .visual-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
      gap: 12px;
    }
    .visual-field {
      display: grid;
      gap: 6px;
      color: var(--muted);
      font-size: 12px;
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: 0.08em;
    }
    .visual-field select,
    .visual-field input[type="range"],
    .visual-field input[type="color"],
    .visual-field input[type="search"],
    .visual-field input[type="text"],
    .visual-field input[type="number"] {
      min-height: 34px;
      width: 100%;
    }
    .visual-field select,
    .visual-field input[type="text"],
    .visual-field input[type="search"],
    .visual-field input[type="number"],
    .visual-field output {
      border: 1px solid var(--line);
      border-radius: 8px;
      background: var(--panel, #ffffff);
      color: var(--ink, var(--text));
      padding: 6px 8px;
      text-transform: none;
      letter-spacing: 0;
      font-weight: 600;
    }
    .visual-field output {
      align-items: center;
      display: flex;
      min-height: 34px;
    }
    .visual-range-row {
      align-items: center;
      display: grid;
      grid-template-columns: minmax(92px, 1fr) minmax(64px, 82px);
      gap: 8px;
    }
    .visual-range-number {
      text-align: right;
    }
    .visual-field[data-disabled="1"] {
      opacity: 0.46;
    }
    .visual-field[data-disabled="1"] select,
    .visual-field[data-disabled="1"] input {
      cursor: not-allowed;
    }
    .visual-check {
      display: flex;
      align-items: center;
      gap: 8px;
      align-self: end;
      min-height: 34px;
    }
    .visual-check input {
      width: 18px;
      height: 18px;
    }
    .visual-swatches {
      display: grid;
      grid-template-columns: repeat(6, minmax(42px, 1fr));
      gap: 8px;
    }
    .visual-swatch input {
      width: 100%;
      height: 36px;
      padding: 0;
      border: 1px solid var(--line);
      border-radius: 8px;
      background: transparent;
      cursor: pointer;
    }
    .visual-swatch[data-disabled="1"] input {
      cursor: not-allowed;
      opacity: 0.72;
    }
    .visual-palette-preview {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(118px, 1fr));
      gap: 8px;
      margin-top: 10px;
    }
    .visual-color-chip {
      appearance: none;
      align-items: center;
      border: 1px solid var(--line);
      border-radius: 8px;
      cursor: pointer;
      display: inline-flex;
      gap: 8px;
      min-width: 0;
      padding: 7px 8px;
      background: var(--panel, #ffffff);
      color: var(--ink, var(--text));
      font-size: 12px;
      font-weight: 700;
      text-align: left;
    }
    .visual-color-chip:focus-visible {
      outline: 2px solid var(--accent, #245a5a);
      outline-offset: 2px;
    }
    .visual-color-chip-swatch {
      border: 1px solid rgba(15, 23, 42, 0.28);
      border-radius: 999px;
      display: inline-block;
      flex: 0 0 18px;
      height: 18px;
      width: 18px;
    }
    .visual-color-chip-label {
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }
    .visual-actions {
      display: flex;
      justify-content: flex-end;
      gap: 8px;
    }
    .visual-actions-inline {
      align-items: end;
      justify-content: flex-start;
      flex-wrap: wrap;
    }
    .visual-point-search-results {
      border: 1px solid var(--line);
      border-radius: 8px;
      grid-column: 1 / -1;
      list-style: none;
      margin: 0;
      max-height: 150px;
      overflow: auto;
      padding: 4px;
      background: var(--panel, #ffffff);
    }
    .visual-point-search-results:empty {
      display: none;
    }
    .visual-point-search-results li {
      margin: 0;
      padding: 0;
    }
    .visual-point-search-results button {
      appearance: none;
      border: 0;
      border-radius: 6px;
      background: transparent;
      color: var(--ink, var(--text));
      cursor: pointer;
      display: block;
      font-size: 12px;
      font-weight: 700;
      line-height: 1.35;
      overflow: hidden;
      padding: 7px 8px;
      text-align: left;
      text-overflow: ellipsis;
      white-space: nowrap;
      width: 100%;
    }
    .visual-point-search-results button:hover,
    .visual-point-search-results button[data-active="1"] {
      background: var(--accent-soft, rgba(23, 105, 170, 0.12));
    }
    .plotly-point-controls {
      align-items: end;
      background: var(--detail-panel-bg, rgba(22, 35, 48, 0.04));
      border: 1px solid var(--line);
      border-radius: 8px;
      display: grid;
      gap: 8px;
      grid-template-columns:
        minmax(170px, 1.4fr) minmax(108px, 0.6fr) minmax(146px, auto)
        minmax(72px, auto) minmax(174px, auto);
      margin-top: 10px;
      padding: 10px;
    }
    .plotly-point-controls label {
      color: var(--muted);
      display: grid;
      font-size: 11px;
      font-weight: 800;
      gap: 4px;
      letter-spacing: 0;
      min-width: 0;
      text-transform: uppercase;
    }
    .plotly-point-controls input[type="search"],
    .plotly-point-controls input[type="color"],
    .plotly-point-controls select,
    .plotly-point-controls output {
      border: 1px solid var(--line);
      border-radius: 8px;
      background: var(--panel, #ffffff);
      color: var(--ink, var(--text));
      font-size: 12px;
      font-weight: 700;
      min-height: 32px;
      min-width: 0;
      padding: 5px 7px;
      width: 100%;
    }
    .plotly-point-controls input[type="color"] {
      padding: 2px;
    }
    .plotly-point-controls button {
      appearance: none;
      border: 1px solid var(--line);
      border-radius: 8px;
      background: var(--panel-strong, var(--panel));
      color: var(--ink, var(--text));
      cursor: pointer;
      font-size: 12px;
      font-weight: 800;
      min-height: 32px;
      padding: 6px 8px;
    }
    .plotly-point-controls button:hover:not(:disabled) {
      border-color: var(--accent);
      color: var(--accent);
    }
    .plotly-point-controls button:disabled {
      cursor: not-allowed;
      opacity: 0.48;
    }
    .plotly-point-nav,
    .plotly-point-actions {
      align-items: end;
      display: flex;
      gap: 6px;
      min-width: 0;
    }
    .plotly-point-nav output {
      align-items: center;
      display: inline-flex;
      justify-content: center;
      min-width: 72px;
      width: auto;
    }
    .plotly-point-selection {
      align-items: center;
      display: none;
      grid-column: 1 / -1;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }
    .plotly-point-controls[data-has-selected="1"] .plotly-point-selection {
      display: flex;
    }
    @media (max-width: 780px) {
      .dashboard-control-bar { width: 100%; justify-content: space-between; }
      .visual-dialog { width: min(100vw - 20px, 760px); }
      .visual-swatches { grid-template-columns: repeat(3, minmax(42px, 1fr)); }
      .plotly-point-controls {
        grid-template-columns: 1fr 1fr;
      }
      .plotly-point-search-field,
      .plotly-point-actions {
        grid-column: 1 / -1;
      }
    }
    """


# Leave snapshot-only pages independent of the interactive recipe panel.
RECIPE_CONTROLS_CSS = """
    .dashboard-control-bar .comparison-scope,
    #dashboard-visual-status {
      flex-basis: 100%;
      max-width: 46ch;
      line-height: 1.45;
      color: var(--ink, var(--text));
    }
    #dashboard-visual-compare[aria-pressed="true"] {
      border-color: currentColor;
      text-decoration: underline;
    }
    .dashboard-control-bar .theme-switch,
    .dashboard-control-bar .theme-option,
    .visual-dialog .visual-section-title,
    .visual-dialog .visual-field,
    .plotly-point-controls label {
      color: var(--ink, var(--text));
    }
    .visual-dialog :focus-visible,
    .dashboard-control-bar :focus-visible,
    .plotly-point-controls :focus-visible {
      outline: 3px solid var(--ink, var(--text));
      outline-offset: 2px;
    }
"""
