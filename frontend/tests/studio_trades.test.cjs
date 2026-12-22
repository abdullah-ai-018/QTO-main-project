const assert = require('node:assert/strict');
const test = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

function loadTsModule(relPath) {
  const modules = new Map();
  const context = vm.createContext({
    Set,
    Map,
    Array,
    Math,
    Object,
    String,
    Number,
    Boolean,
    Error,
  });
  function load(name) {
    if (!name.startsWith('@/') && !name.startsWith('.')) return {};
    const target = name.startsWith('@/')
      ? path.join(__dirname, '..', name.slice(2) + '.ts')
      : path.resolve(path.dirname(path.join(__dirname, '..', relPath)), name + '.ts');
    if (modules.has(target)) return modules.get(target).exports;
    if (!fs.existsSync(target)) return {};
    const module = { exports: {} };
    modules.set(target, module);
    const compiled = ts.transpileModule(fs.readFileSync(target, 'utf8'), {
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
    }).outputText;
    vm.runInContext(`(function(require,module,exports){${compiled}\n})`, context, { filename: target })(load, module, module.exports);
    return module.exports;
  }
  return load('@/' + relPath.replace(/\.ts$/, ''));
}

test('no duplicate standalone Roofing workspace or page inspector exists', () => {
  const roofingDir = path.join(__dirname, '..', 'components', 'roofing');
  assert.equal(fs.existsSync(roofingDir), false, 'components/roofing duplicate workspace must remain retired');
});

test('both drywall and roofing use the shared Takeoff Studio page and components', () => {
  const studioPath = path.join(__dirname, '..', 'app', 'projects', '[id]', 'sheets', '[sheetId]', 'page.tsx');
  const src = fs.readFileSync(studioPath, 'utf8');
  for (const symbol of ['<Viewer', '<ToolsBar', '<LeftPanel', '<RightPanel', '<QuantityDrawer']) {
    assert.ok(src.includes(symbol), `Shared studio must render ${symbol}`);
  }
  assert.ok(src.includes('setTrade(p.trade || "drywall")'), 'SheetViewerPage must resolve p.trade');
  assert.ok(src.includes('getTradeStudioConfig(trade)'), 'SheetWorkspace must load trade studio config');
});

test('NewProject runs PDF-first upload -> trade selection dropdown -> project creation/processing flow', () => {
  const newProjPath = path.join(__dirname, '..', 'components', 'dashboard', 'NewProject.tsx');
  const src = fs.readFileSync(newProjPath, 'utf8');
  assert.ok(src.includes('step === "upload"'), 'NewProject must include initial PDF staging step before project creation');
  assert.ok(src.includes('<select aria-label="Project trade"'), 'NewProject must ask trade in a dropdown');
  assert.ok(src.includes('/roofing/projects/${target.id}/documents'), 'Roofing upload routes to roofing endpoint');
  assert.ok(src.includes('/projects/${target.id}/files'), 'Drywall upload routes to drywall endpoint');
});

test('applyToolOverrides maps Polygon, Line, Count and Cutout identically across shared tool IDs', () => {
  const trades = loadTsModule('lib/trades.ts');
  const toolsMod = loadTsModule('components/viewer/tools.ts');

  const drywallTools = trades.applyToolOverrides(toolsMod.TOOL_GROUPS, 'drywall').flatMap((g) => g.tools);
  const roofingTools = trades.applyToolOverrides(toolsMod.TOOL_GROUPS, 'roofing').flatMap((g) => g.tools);

  const byId = (list) => Object.fromEntries(list.map((t) => [t.id, t]));
  const d = byId(drywallTools);
  const r = byId(roofingTools);

  assert.equal(d.area.label, 'Polygon area');
  assert.equal(d.rect.label, 'Rectangle area');
  assert.equal(d.linear.label, 'Wall');
  assert.equal(d.count.label, 'Count');

  assert.equal(r.area.label, 'Roof Polygon');
  assert.equal(r.rect.label, 'Roof Plane');
  assert.equal(r.linear.label, 'Ridge / Valley');
  assert.equal(r.count.label, 'Penetration');
  assert.equal(r.cutout.label, 'Curb Cutout');
  assert.equal(r.angle.label, 'Slope / Angle');
});

test('roofing studio adapters map pages, conditions, items, squares and visual overlays accurately', () => {
  const trades = loadTsModule('lib/trades.ts');

  const sheet = trades.roofPageToSheet({
    id: 'pg-1',
    document_id: 'doc-1',
    project_id: 'proj-1',
    page_number: 2,
    drawing_number: 'A2.01',
    extracted_title: 'ROOF PLAN',
    width: 1200,
    height: 900,
    dpi: 150,
    scale_text: '1/8" = 1\'-0"',
    pixels_per_foot: 18.75,
    scale_source: 'detected',
    scale_verified: true,
    default_pitch: '4:12',
    ocr_status: 'done',
    classification: {
      id: 'cls-1',
      detected_page_type: 'Roof Plan',
      classification_confidence: 0.96,
      detection_source: 'rules',
      review_status: 'verified',
      drawing_number: 'A2.01',
      extracted_title: 'ROOF PLAN',
      revision_identifier: null,
    },
    entity_counts: {},
    reference_count: 0,
  });
  assert.equal(sheet.page_index, 1);
  assert.equal(sheet.number, 'A2.01');
  assert.equal(sheet.wall_height_note, '4:12');
  assert.equal(sheet.scale_verified, true);

  const item = trades.roofItemToTakeoffItem({
    id: 'it-1',
    project_id: 'proj-1',
    page_id: 'pg-1',
    condition_id: 'cond-1',
    kind: 'area',
    points: [[0, 0], [100, 0], [100, 100], [0, 100]],
    holes: [],
    quantity: 100,
    pitch: '4:12',
    slope_factor: 1.0541,
    surface_quantity: 105.41,
    squares: 1.0541,
    evidence: { source: 'manual' },
    created_at: '2026-01-01T00:00:00Z',
  });
  assert.equal(item.quantity, 105.41);
  assert.equal(item.evidence.roof_pitch, '4:12');
  assert.equal(item.evidence.slope_factor, 1.0541);

  const summaries = trades.roofSummaryToSheetSummaries([
    {
      sheet_id: 'pg-1',
      number: 'A2.01',
      title: 'ROOF PLAN',
      rows: [
        {
          condition_id: 'cond-1',
          name: 'TPO Membrane',
          tag: 'RA-1',
          color: '#eab308',
          kind: 'area',
          unit: 'sq ft',
          item_count: 1,
          plan_quantity: 100,
          pitch: '4:12',
          surface_quantity: 105.41,
          waste_pct: 10,
          total_with_waste: 115.95,
          squares: 1.16,
          missing_scale: false,
        },
      ],
    },
  ]);
  assert.equal(summaries[0].rows[0].board_sheets, 1.16);
  assert.equal(summaries[0].rows[0].board_size, '4:12');

  const overlays = trades.roofDetailToOverlays({
    page: { id: 'pg-1' },
    entities: [
      { id: 'ent-1', category: 'geometry', entity_type: 'roof_plane', label: 'MAIN ROOF', bbox: [10, 20, 110, 120], verified: false },
    ],
    outbound_references: [],
    inbound_references: [],
    audit_events: [],
  }, true);
  assert.equal(overlays.length, 1);
  assert.equal(overlays[0].tag, 'MAIN ROOF');
  assert.deepEqual([...overlays[0].box], [10, 20, 110, 120]);
});
