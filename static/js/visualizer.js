// ============================================================
// VoxQuery - Live Schema & SQL Execution Visualization
// ============================================================

(function () {
  const vizPanel = document.getElementById('vizPanel');
  if (!vizPanel) return;

  const vizStatusBadge = document.getElementById('vizStatusBadge');
  const vizReplayBtn = document.getElementById('vizReplayBtn');
  const vizResetBtn = document.getElementById('vizResetBtn');
  const vizToggleBtn = document.getElementById('vizToggleBtn');

  const vizEmpty = document.getElementById('vizEmpty');
  const vizFallback = document.getElementById('vizFallback');
  const vizFallbackMsg = document.getElementById('vizFallbackMsg');
  const vizFallbackSql = document.getElementById('vizFallbackSql');
  const vizStage = document.getElementById('vizStage');

  const vizStepTag = document.getElementById('vizStepTag');
  const vizNarrationText = document.getElementById('vizNarrationText');
  const vizTablesWrap = document.getElementById('vizTablesWrap');
  const vizJoinSvg = document.getElementById('vizJoinSvg');
  const vizTables = document.getElementById('vizTables');

  const vizColumnsCard = document.getElementById('vizColumnsCard');
  const vizColumnsBody = document.getElementById('vizColumnsBody');
  const vizConditionsCard = document.getElementById('vizConditionsCard');
  const vizConditionsBody = document.getElementById('vizConditionsBody');
  const vizJoinsCard = document.getElementById('vizJoinsCard');
  const vizJoinsBody = document.getElementById('vizJoinsBody');

  const vizExecNodes = document.getElementById('vizExecNodes');
  const vizResultsBridge = document.getElementById('vizResultsBridge');
  const vizResultsCount = document.getElementById('vizResultsCount');
  const vizResultsPreview = document.getElementById('vizResultsPreview');

  const stepBtns = [...document.querySelectorAll('[data-viz-step]')];

  let currentData = null;
  let currentStep = 0;
  let playbackTimer = null;
  let execStepTimer = null;

  function escapeHtml(val) {
    const str = val === null || val === undefined ? '' : String(val);
    return str
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function formatCellValue(val) {
    if (val === null || val === undefined) return 'NULL';
    if (typeof val === 'number') return val.toLocaleString('en-IN');
    return String(val);
  }

  function formatColHeader(col) {
    return String(col).replace(/_/g, ' ').replace(/\b\w/g, c => c.toUpperCase());
  }

  function clearTimers() {
    if (playbackTimer) {
      clearTimeout(playbackTimer);
      playbackTimer = null;
    }
    if (execStepTimer) {
      clearInterval(execStepTimer);
      execStepTimer = null;
    }
  }

  function setCollapsed(collapsed) {
    vizPanel.classList.toggle('collapsed', collapsed);
    vizToggleBtn.setAttribute('aria-expanded', String(!collapsed));
    vizToggleBtn.textContent = collapsed ? 'Expand' : 'Collapse';
    if (!collapsed && currentData && currentData.supported) {
      requestAnimationFrame(() => drawJoinConnectors(currentStep >= 4));
    }
  }

  vizToggleBtn.addEventListener('click', () => {
    const isCollapsed = vizPanel.classList.contains('collapsed');
    setCollapsed(!isCollapsed);
  });

  function renderTables(viz) {
    const tables = viz.tables || [];
    vizTables.innerHTML = tables
      .map(t => {
        const selectedSet = new Set(t.selected_columns || []);
        const joinSet = new Set(t.join_columns || []);
        const condSet = new Set(t.condition_columns || []);
        const fkSet = new Set((t.foreign_keys || []).map(fk => fk.column));
        const roleLabel = t.role === 'JOIN' ? (t.join_type || 'JOIN') : 'FROM';
        const isJoinRole = t.role === 'JOIN';

        const colsHtml = (t.all_columns || [])
          .map(col => {
            const isPk = col === t.primary_key;
            const isFk = fkSet.has(col);
            const keyBadge = isPk
              ? '<span class="viz-col-key">PK</span>'
              : isFk
              ? '<span class="viz-col-key">FK</span>'
              : '';

            const tags = [];
            if (selectedSet.has(col)) tags.push('<span class="viz-col-tag tag-select">SELECT</span>');
            if (condSet.has(col)) tags.push('<span class="viz-col-tag tag-where">WHERE</span>');
            if (joinSet.has(col)) tags.push('<span class="viz-col-tag tag-join">JOIN</span>');

            return `
              <div class="viz-col-row"
                   data-table="${escapeHtml(t.name)}"
                   data-col="${escapeHtml(col)}"
                   data-selected="${selectedSet.has(col) ? '1' : '0'}"
                   data-where="${condSet.has(col) ? '1' : '0'}"
                   data-join="${joinSet.has(col) ? '1' : '0'}">
                <div class="viz-col-left">
                  ${keyBadge}
                  <span>${escapeHtml(col)}</span>
                </div>
                <div class="viz-col-tags">${tags.join('')}</div>
              </div>
            `;
          })
          .join('');

        return `
          <div class="viz-table-card" data-card-table="${escapeHtml(t.name)}">
            <div class="viz-table-head">
              <div class="viz-table-name">
                <span>${escapeHtml(t.name)}</span>
                ${t.alias ? `<span class="viz-table-alias">AS ${escapeHtml(t.alias)}</span>` : ''}
              </div>
              <span class="viz-table-role ${isJoinRole ? 'is-join-role' : ''}">${escapeHtml(roleLabel)}</span>
            </div>
            <div class="viz-col-list">${colsHtml}</div>
          </div>
        `;
      })
      .join('');
  }

  function renderDetails(viz) {
    // Columns
    const selectItems = viz.select_items || [];
    if (selectItems.length === 0) {
      vizColumnsBody.innerHTML = '<p class="viz-muted">No projected columns detected.</p>';
    } else {
      vizColumnsBody.innerHTML = selectItems
        .map(item => {
          const source = item.table && item.column
            ? `${item.table}.${item.column}`
            : item.expression;
          const aggBadge = item.aggregate ? `<span class="viz-cond-conn">${escapeHtml(item.aggregate)}</span> ` : '';
          return `
            <div class="viz-pill-item">
              <span>${aggBadge}${escapeHtml(source)}</span>
              <span class="viz-pill-sub">&rarr; ${escapeHtml(item.output_column)}</span>
            </div>
          `;
        })
        .join('');
    }

    // Conditions & clauses
    const conditions = viz.conditions || [];
    const extraClauses = [];
    if (viz.group_by && viz.group_by.length) {
      extraClauses.push(`GROUP BY ${viz.group_by.map(g => g.raw).join(', ')}`);
    }
    if (viz.having) {
      extraClauses.push(`HAVING ${viz.having}`);
    }
    if (viz.order_by && viz.order_by.length) {
      extraClauses.push(`ORDER BY ${viz.order_by.map(o => `${o.expression} ${o.direction}`).join(', ')}`);
    }
    if (viz.limit !== null && viz.limit !== undefined) {
      extraClauses.push(`LIMIT ${viz.limit}`);
    }

    let condHtml = '';
    if (conditions.length === 0) {
      condHtml += '<p class="viz-muted">No WHERE filter &mdash; all rows proceed.</p>';
    } else {
      condHtml += conditions
        .map(c => {
          const conn = c.connector ? `<span class="viz-cond-conn">${escapeHtml(c.connector)}</span>` : '';
          if (c.operator && (c.table || c.column)) {
            const isSimpleRef = !c.lhs || /^[`"[]?[a-z_][a-z0-9_]*[`"\]]?(?:\.[`"[]?[a-z_][a-z0-9_]*[`"\]]?)?$/i.test(c.lhs.trim());
            const target = isSimpleRef
              ? (c.table ? `${c.table}.${c.column}` : c.column)
              : c.lhs.trim();
            return `
              <div class="viz-pill-item">
                <span>${conn} ${escapeHtml(target)} <span class="viz-cond-op">${escapeHtml(c.operator)}</span> ${escapeHtml(c.value ?? '')}</span>
              </div>
            `;
          }
          return `<div class="viz-pill-item"><span>${conn} ${escapeHtml(c.raw)}</span></div>`;
        })
        .join('');
    }

    if (extraClauses.length) {
      condHtml += extraClauses
        .map(cl => `<div class="viz-pill-item"><span class="viz-pill-sub">${escapeHtml(cl)}</span></div>`)
        .join('');
    }
    vizConditionsBody.innerHTML = condHtml;

    // Joins
    const joins = viz.joins || [];
    if (joins.length === 0) {
      vizJoinsBody.innerHTML = '<p class="viz-muted">Single-table query &mdash; no JOIN required.</p>';
    } else {
      vizJoinsBody.innerHTML = joins
        .map(j => `
          <div class="viz-pill-item">
            <span class="viz-cond-conn">${escapeHtml(j.join_type || 'JOIN')}</span>
            <span>${escapeHtml(j.relationship || j.condition)}</span>
          </div>
        `)
        .join('');
    }
  }

  function renderExecutionNodes(viz) {
    const execSteps = viz.execution_steps || [];
    vizExecNodes.innerHTML = execSteps
      .map(
        (s, idx) => `
        <div class="viz-exec-node ${s.active ? '' : 'is-skipped'}" data-exec-idx="${idx}">
          <div class="viz-exec-node-title">${s.step}. ${escapeHtml(s.title)}</div>
          <div class="viz-exec-node-detail">${escapeHtml(s.detail)}</div>
        </div>
      `
      )
      .join('');
  }

  function renderResultsBridge(viz, columns, rows, responseTimeMs) {
    const rowCount = Array.isArray(rows) ? rows.length : 0;
    const timing = responseTimeMs !== null && responseTimeMs !== undefined
      ? ` · ${Number(responseTimeMs).toFixed(2)} ms`
      : '';
    vizResultsCount.textContent = `${rowCount} matching ${rowCount === 1 ? 'row' : 'rows'}${timing}`;

    if (!columns || columns.length === 0 || rowCount === 0) {
      vizResultsPreview.innerHTML =
        '<p class="viz-muted">0 matching records returned &mdash; no rows satisfied the active query criteria.</p>';
      return;
    }

    const preview = rows.slice(0, 8);
    const headerHtml = columns.map(c => `<th>${escapeHtml(formatColHeader(c))}</th>`).join('');
    const bodyHtml = preview
      .map(
        (r, idx) =>
          `<tr class="is-matched-row" style="animation-delay:${idx * 45}ms">${r
            .map(cell => `<td>${escapeHtml(formatCellValue(cell))}</td>`)
            .join('')}</tr>`
      )
      .join('');

    const noteHtml =
      rowCount > preview.length
        ? `<div class="viz-preview-note">Showing top ${preview.length} of ${rowCount} matched rows (full dataset in panel 04 above).</div>`
        : '';

    vizResultsPreview.innerHTML = `
      <table class="viz-preview-table">
        <thead><tr>${headerHtml}</tr></thead>
        <tbody>${bodyHtml}</tbody>
      </table>
      ${noteHtml}
    `;
  }

  function drawJoinConnectors(highlightJoins) {
    if (!vizJoinSvg || !vizTablesWrap || !currentData || !currentData.supported) return;
    const joins = currentData.joins || [];
    vizJoinSvg.innerHTML = '';
    if (joins.length === 0) return;

    const wrapRect = vizTablesWrap.getBoundingClientRect();
    if (wrapRect.width === 0 || wrapRect.height === 0) return;

    vizJoinSvg.setAttribute('viewBox', `0 0 ${wrapRect.width} ${wrapRect.height}`);

    const defs = document.createElementNS('http://www.w3.org/2000/svg', 'defs');
    const marker = document.createElementNS('http://www.w3.org/2000/svg', 'marker');
    marker.setAttribute('id', 'vizArrowHead');
    marker.setAttribute('markerWidth', '7');
    marker.setAttribute('markerHeight', '7');
    marker.setAttribute('refX', '6');
    marker.setAttribute('refY', '3.5');
    marker.setAttribute('orient', 'auto');
    const poly = document.createElementNS('http://www.w3.org/2000/svg', 'polygon');
    poly.setAttribute('points', '0 0, 7 3.5, 0 7');
    poly.setAttribute('fill', '#e8a33d');
    marker.appendChild(poly);
    defs.appendChild(marker);
    vizJoinSvg.appendChild(defs);

    joins.forEach((j, idx) => {
      if (!j.left_table || !j.left_column || !j.right_table || !j.right_column) return;
      const elA = vizTables.querySelector(
        `[data-table="${CSS.escape(j.left_table)}"][data-col="${CSS.escape(j.left_column)}"]`
      );
      const elB = vizTables.querySelector(
        `[data-table="${CSS.escape(j.right_table)}"][data-col="${CSS.escape(j.right_column)}"]`
      );
      if (!elA || !elB) return;

      const rA = elA.getBoundingClientRect();
      const rB = elB.getBoundingClientRect();

      let x1, y1, x2, y2, cx1, cy1, cx2, cy2, labelX, labelY;
      const sameRowish = Math.abs((rA.top + rA.height / 2) - (rB.top + rB.height / 2)) < 260;

      if (sameRowish && rA.right <= rB.left + 8) {
        const span = rB.left - rA.right;
        if (span > 90) {
          // Non-adjacent cards: arc cleanly over intermediate card(s)
          x1 = rA.left + rA.width * 0.5 - wrapRect.left;
          y1 = rA.top - wrapRect.top;
          x2 = rB.left + rB.width * 0.5 - wrapRect.left;
          y2 = rB.top - wrapRect.top;
          const arcY = Math.min(y1, y2) - (36 + idx * 12);
          cx1 = x1;
          cy1 = arcY;
          cx2 = x2;
          cy2 = arcY;
          labelX = (x1 + x2) / 2;
          labelY = 0.25 * (y1 + y2) / 2 + 0.75 * arcY;
        } else {
          x1 = rA.right - wrapRect.left;
          y1 = rA.top + rA.height / 2 - wrapRect.top;
          x2 = rB.left - wrapRect.left;
          y2 = rB.top + rB.height / 2 - wrapRect.top;
          const dx = Math.max(28, (x2 - x1) * 0.5);
          cx1 = x1 + dx;
          cy1 = y1;
          cx2 = x2 - dx;
          cy2 = y2;
          labelX = (x1 + x2) / 2;
          labelY = (y1 + y2) / 2;
        }
      } else if (sameRowish && rB.right <= rA.left + 8) {
        const span = rA.left - rB.right;
        if (span > 90) {
          x1 = rA.left + rA.width * 0.5 - wrapRect.left;
          y1 = rA.top - wrapRect.top;
          x2 = rB.left + rB.width * 0.5 - wrapRect.left;
          y2 = rB.top - wrapRect.top;
          const arcY = Math.min(y1, y2) - (36 + idx * 12);
          cx1 = x1;
          cy1 = arcY;
          cx2 = x2;
          cy2 = arcY;
          labelX = (x1 + x2) / 2;
          labelY = 0.25 * (y1 + y2) / 2 + 0.75 * arcY;
        } else {
          x1 = rA.left - wrapRect.left;
          y1 = rA.top + rA.height / 2 - wrapRect.top;
          x2 = rB.right - wrapRect.left;
          y2 = rB.top + rB.height / 2 - wrapRect.top;
          const dx = Math.max(28, (x1 - x2) * 0.5);
          cx1 = x1 - dx;
          cy1 = y1;
          cx2 = x2 + dx;
          cy2 = y2;
          labelX = (x1 + x2) / 2;
          labelY = (y1 + y2) / 2;
        }
      } else {
        // Stacked vertically on mobile/narrow screens: curve along right margin
        x1 = rA.right - wrapRect.left - 8;
        y1 = rA.top + rA.height / 2 - wrapRect.top;
        x2 = rB.right - wrapRect.left - 8;
        y2 = rB.top + rB.height / 2 - wrapRect.top;
        const offset = 22 + idx * 10;
        cx1 = Math.max(x1, x2) + offset;
        cy1 = y1;
        cx2 = Math.max(x1, x2) + offset;
        cy2 = y2;
        labelX = (x1 + x2) / 2 + offset * 0.75;
        labelY = (y1 + y2) / 2;
      }

      const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
      path.setAttribute('d', `M ${x1} ${y1} C ${cx1} ${cy1}, ${cx2} ${cy2}, ${x2} ${y2}`);
      path.setAttribute('class', `viz-join-path ${highlightJoins ? 'is-highlighted' : ''}`);
      path.setAttribute('marker-end', 'url(#vizArrowHead)');
      vizJoinSvg.appendChild(path);

      if (highlightJoins) {
        const mx = labelX;
        const my = labelY;
        const label = `${j.left_column} = ${j.right_column}`;
        const labelW = Math.max(66, label.length * 6.5 + 14);

        const bg = document.createElementNS('http://www.w3.org/2000/svg', 'rect');
        bg.setAttribute('x', String(mx - labelW / 2));
        bg.setAttribute('y', String(my - 10));
        bg.setAttribute('width', String(labelW));
        bg.setAttribute('height', '19');
        bg.setAttribute('rx', '5');
        bg.setAttribute('class', 'viz-join-label-bg');
        vizJoinSvg.appendChild(bg);

        const txt = document.createElementNS('http://www.w3.org/2000/svg', 'text');
        txt.setAttribute('x', String(mx));
        txt.setAttribute('y', String(my + 3));
        txt.setAttribute('text-anchor', 'middle');
        txt.setAttribute('class', 'viz-join-label-text');
        txt.textContent = label;
        vizJoinSvg.appendChild(txt);
      }
    });
  }

  function applyStepHighlights(stepNum) {
    if (!currentData || !currentData.supported) return;
    currentStep = stepNum;
    if (execStepTimer) {
      clearInterval(execStepTimer);
      execStepTimer = null;
    }

    const hasConditions = (currentData.conditions || []).length > 0;
    const hasJoins = (currentData.joins || []).length > 0;

    stepBtns.forEach(btn => {
      const s = Number(btn.dataset.vizStep);
      btn.classList.remove('is-active', 'is-done', 'is-na');
      if (s === 3 && !hasConditions) btn.classList.add('is-na');
      if (s === 4 && !hasJoins) btn.classList.add('is-na');
      if (s < stepNum) btn.classList.add('is-done');
      else if (s === stepNum) btn.classList.add('is-active');
    });

    const cards = [...vizTables.querySelectorAll('.viz-table-card')];
    cards.forEach(c => c.classList.toggle('is-emphasized', stepNum === 1 || stepNum >= 5));

    const colRows = [...vizTables.querySelectorAll('.viz-col-row')];
    colRows.forEach(row => {
      row.classList.remove('hl-select', 'hl-where', 'hl-join');
      const isSel = row.dataset.selected === '1';
      const isWhere = row.dataset.where === '1';
      const isJoin = row.dataset.join === '1';

      if (stepNum === 2 && isSel) row.classList.add('hl-select');
      else if (stepNum === 3 && isWhere) row.classList.add('hl-where');
      else if (stepNum === 4 && isJoin) row.classList.add('hl-join');
      else if (stepNum >= 5) {
        if (isJoin) row.classList.add('hl-join');
        if (isWhere) row.classList.add('hl-where');
        if (isSel) row.classList.add('hl-select');
      }
    });

    vizColumnsCard.classList.toggle('is-focused', stepNum === 2);
    vizConditionsCard.classList.toggle('is-focused', stepNum === 3);
    vizJoinsCard.classList.toggle('is-focused', stepNum === 4);
    vizResultsBridge.classList.toggle('is-focused', stepNum === 6);

    const execNodeEls = [...vizExecNodes.querySelectorAll('.viz-exec-node')];
    execNodeEls.forEach(n => n.classList.remove('is-running', 'is-complete'));

    if (stepNum === 5) {
      let idx = 0;
      execStepTimer = setInterval(() => {
        if (idx > 0 && execNodeEls[idx - 1]) {
          execNodeEls[idx - 1].classList.remove('is-running');
          execNodeEls[idx - 1].classList.add('is-complete');
        }
        if (idx < execNodeEls.length) {
          execNodeEls[idx].classList.add('is-running');
          idx++;
        } else {
          clearInterval(execStepTimer);
          execStepTimer = null;
        }
      }, 160);
    } else if (stepNum === 6) {
      execNodeEls.forEach(n => {
        if (!n.classList.contains('is-skipped')) n.classList.add('is-complete');
      });
    }

    drawJoinConnectors(stepNum >= 4);

    // Narration text
    const tableNames = (currentData.tables || []).map(t => t.name).join(', ');
    const selNames = (currentData.select_items || []).map(i => i.output_column).join(', ');
    const condCount = (currentData.conditions || []).length;
    const joinCount = (currentData.joins || []).length;
    const rowCount = currentData.results_summary ? currentData.results_summary.row_count : 0;

    const narrations = {
      1: ['STEP 1 · TABLES', `Identified database table(s) in scope: ${tableNames}.`],
      2: ['STEP 2 · COLUMNS', `Selected ${currentData.select_items.length} output column(s): ${selNames}.`],
      3: [
        'STEP 3 · CONDITIONS',
        condCount
          ? `Filtering records using ${condCount} WHERE condition(s).`
          : 'No WHERE clause present; all candidate rows advance.',
      ],
      4: [
        'STEP 4 · JOINS',
        joinCount
          ? `Linking ${currentData.tables.length} tables across ${joinCount} JOIN relationship(s).`
          : 'Single-table query — no JOIN links required.',
      ],
      5: ['STEP 5 · EXECUTION', 'Streaming records through scan, join, filter, and projection stages.'],
      6: [
        'STEP 6 · RESULTS',
        rowCount === 0
          ? 'Execution finished with 0 matching records.'
          : `Execution finished — highlighted ${rowCount} matching ${rowCount === 1 ? 'record' : 'records'} connected to results.`,
      ],
    };

    const [tag, text] = narrations[stepNum] || ['READY', ''];
    vizStepTag.textContent = tag;
    vizNarrationText.textContent = text;
  }

  function playAnimation() {
    if (!currentData || !currentData.supported) return;
    clearTimers();
    let step = 1;

    function advance() {
      applyStepHighlights(step);
      if (step < 6) {
        const delay = step === 5 ? 950 : 750;
        step += 1;
        playbackTimer = setTimeout(advance, delay);
      } else {
        playbackTimer = null;
      }
    }

    advance();
  }

  stepBtns.forEach(btn => {
    btn.addEventListener('click', () => {
      if (!currentData || !currentData.supported) return;
      clearTimers();
      applyStepHighlights(Number(btn.dataset.vizStep));
    });
  });

  vizReplayBtn.addEventListener('click', () => {
    if (!currentData || !currentData.supported) return;
    setCollapsed(false);
    playAnimation();
  });

  vizResetBtn.addEventListener('click', () => {
    if (!currentData || !currentData.supported) return;
    clearTimers();
    applyStepHighlights(1);
  });

  if (typeof ResizeObserver !== 'undefined' && vizTablesWrap) {
    const observer = new ResizeObserver(() => {
      if (currentData && currentData.supported && !vizPanel.classList.contains('collapsed')) {
        drawJoinConnectors(currentStep >= 4);
      }
    });
    observer.observe(vizTablesWrap);
  }
  window.addEventListener('resize', () => {
    if (currentData && currentData.supported && !vizPanel.classList.contains('collapsed')) {
      drawJoinConnectors(currentStep >= 4);
    }
  });

  window.VoxVisualizer = {
    render({ sql, columns, rows, responseTimeMs, visualization }) {
      clearTimers();
      currentData = visualization || {
        supported: false,
        sql: sql || '',
        unsupported_reason: 'Visualization metadata was not returned for this query.',
      };

      vizEmpty.style.display = 'none';
      setCollapsed(false);

      if (!currentData.supported) {
        vizStage.style.display = 'none';
        vizFallback.style.display = 'block';
        vizFallbackMsg.textContent =
          currentData.unsupported_reason || 'This SQL query pattern cannot be step-visualized.';
        vizFallbackSql.textContent = currentData.sql || sql || '';
        vizStatusBadge.textContent = 'unsupported SQL';
        vizStatusBadge.className = 'viz-badge unsupported';
        vizReplayBtn.disabled = true;
        vizResetBtn.disabled = true;
        return;
      }

      vizFallback.style.display = 'none';
      vizStage.style.display = 'block';
      vizStatusBadge.textContent = 'live';
      vizStatusBadge.className = 'viz-badge active';
      vizReplayBtn.disabled = false;
      vizResetBtn.disabled = false;

      renderTables(currentData);
      renderDetails(currentData);
      renderExecutionNodes(currentData);
      renderResultsBridge(currentData, columns, rows, responseTimeMs);

      requestAnimationFrame(() => {
        playAnimation();
      });
    },

    reset() {
      clearTimers();
      currentData = null;
      currentStep = 0;
      vizStage.style.display = 'none';
      vizFallback.style.display = 'none';
      vizEmpty.style.display = 'block';
      vizJoinSvg.innerHTML = '';
      vizStatusBadge.textContent = 'ready';
      vizStatusBadge.className = 'viz-badge';
      vizReplayBtn.disabled = true;
      vizResetBtn.disabled = true;
    },
  };
})();

