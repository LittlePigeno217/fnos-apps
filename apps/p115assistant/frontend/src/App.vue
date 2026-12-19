<template>
<div class="app">
  <aside class="sidebar">
    <nav class="nav" id="tabs" aria-label="主导航">
      <button data-tab="drive" class="active" aria-current="page" title="网盘">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/></svg>
        网盘
      </button>
      <button data-tab="upload" title="上传">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 16V4"/><path d="m6 9 6-5 6 5"/><path d="M4 20h16"/></svg>
        上传
      </button>
      <button data-tab="link" title="STRM">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><rect x="8" y="8" width="8" height="8" rx="4"/><path d="M10.8 13.2a5 5 0 0 0 7 0l2-2a5 5 0 0 0-7.1-7.1l-.9.9"/></svg>
        STRM
      </button>
      <button data-tab="signin" title="签到">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3v18"/><path d="M17 8H9.5a3.5 3.5 0 0 0 0 7H12a3.5 3.5 0 0 1 0 7H6"/></svg>
        签到
      </button>
      <button data-tab="records" title="日志">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><path d="M3 3v5h5"/><path d="M12 7v5l3 3"/></svg>
        日志
      </button>
      <button data-tab="dup" title="查重">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><rect x="4" y="4" width="10" height="10" rx="1.5"/><rect x="10" y="10" width="10" height="10" rx="1.5"/></svg>
        查重
      </button>
      <button data-tab="settings" title="设置">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .34 1.87l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.7 1.7 0 0 0-1.87-.34 1.7 1.7 0 0 0-1 1.55V21a2 2 0 1 1-4 0v-.09a1.7 1.7 0 0 0-1.1-1.55 1.7 1.7 0 0 0-1.87.34l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.7 1.7 0 0 0 .34-1.87 1.7 1.7 0 0 0-1.55-1H3a2 2 0 1 1 0-4h.09a1.7 1.7 0 0 0 1.55-1.1 1.7 1.7 0 0 0-.34-1.87l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.7 1.7 0 0 0 1.87.34h.5a1.7 1.7 0 0 0 1-1.55V3a2 2 0 1 1 4 0v.09a1.7 1.7 0 0 0 1.1 1.55 1.7 1.7 0 0 0 1.87-.34l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.7 1.7 0 0 0-.34 1.87v.5a1.7 1.7 0 0 0 1.55 1H21a2 2 0 1 1 0 4h-.09a1.7 1.7 0 0 0-1.55 1z"/></svg>
        设置
      </button>
    </nav>
  </aside>

  <div class="main">
    <header class="topbar">
      <span class="page-crumb">115网盘助手</span>
      <span class="page-crumb-sep" aria-hidden="true">/</span>
      <h1 class="page-title" id="pageTitle">网盘</h1>
      <span class="grow"></span>
      <span class="status-capsule" id="statusCapsule" hidden>
        <span class="cap-seg cap-on" id="capWatch" hidden></span>
        <span class="cap-seg" id="capUpload" hidden></span>
        <span class="cap-seg cap-warn" id="capRisk" hidden></span>
      </span>
      <div class="acct" id="acctBox">
        <button class="acct-btn" id="acctBtn" data-onclick="toggleAcctMenu(event)" aria-haspopup="true" aria-expanded="false" title="账号">
          <span class="acct-avatar" id="acctAvatar">?</span>
          <span class="acct-label" id="acctLabel" title="未登录">未登录</span>
          <span class="badge neutral acct-ct" id="acctCtBadge" hidden title="登录所用客户端"></span>
        </button>
        <div class="acct-menu" id="acctMenu" hidden>
          <div class="acct-head">
            <div class="acct-name" id="acctName">未登录</div>
            <div class="acct-sub" id="acctSub">115 网盘助手</div>
            <div class="acct-sub" id="acctClientLine" hidden></div>
          </div>
          <button class="acct-item" data-onclick="acctLogin()">登录 / 切换账号</button>
          <button class="acct-item acct-danger" data-onclick="acctLogout()">退出登录</button>
        </div>
      </div>
    </header>
    <div class="content">

      <!-- 扫码登录弹窗 -->
      <div id="qrOverlay" class="qr-overlay" hidden>
        <div class="qr-card" role="dialog" aria-modal="true" aria-label="115 扫码登录">
          <button class="qr-close" data-onclick="closeQr()" aria-label="关闭">✕</button>
          <h3>115 扫码登录</h3>
          <div class="qr-methods" id="qrMethods" role="group" aria-label="登录方式">
            <button data-ct="alipaymini" class="on">支付宝</button>
            <button data-ct="wechatmini">微信</button>
            <button data-ct="115android">安卓</button>
            <button data-ct="115ios">iOS</button>
            <button data-ct="web">网页</button>
            <button data-ct="115ipad">PAD</button>
            <button data-ct="tv">TV</button>
          </div>
          <div class="qr-box">
            <canvas id="qrCanvas" width="248" height="248"></canvas>
            <div class="qr-loading" id="qrLoading">获取二维码…</div>
          </div>
          <p class="err" id="qrErr" hidden></p>
          <p class="qr-hint muted" id="qrHint"></p>
          <div class="qr-foot">
            <button class="btn" data-onclick="closeQr()">取消</button>
            <button class="btn" data-onclick="fetchQr()" id="qrRefresh">刷新二维码</button>
          </div>
        </div>
      </div>

      <!-- 115 目录选择弹窗 -->
      <div id="targetOverlay" class="qr-overlay" hidden>
        <div class="qr-card" role="dialog" aria-modal="true" aria-label="选择 115 目录" style="text-align:left">
          <button class="qr-close" data-onclick="closeTargetPicker()" aria-label="关闭">✕</button>
          <h3 style="text-align:center">选择 115 目录</h3>
          <div class="termline" style="margin:0 0 10px">
            <span class="term-prompt">❯</span>
            <span class="term-path" id="targetCrumb">/</span>
            <span class="grow" style="flex:1"></span>
            <button class="btn btn-sm" data-onclick="targetGoUp()" id="targetUpBtn">上级</button>
          </div>
          <div class="table-wrap" style="max-height:280px;overflow-y:auto">
            <table id="targetTable" hidden>
              <thead><tr><th>目录</th></tr></thead>
              <tbody></tbody>
            </table>
          </div>
          <p class="empty-state" id="targetEmpty">加载中…</p>
          <div class="qr-foot" style="justify-content:space-between">
            <span class="muted" id="targetSel">未选择目录</span>
            <span style="display:flex;gap:var(--sp-2)">
              <button class="btn" data-onclick="closeTargetPicker()">取消</button>
              <button class="btn primary" data-onclick="targetConfirm()" id="targetConfirmBtn" disabled>确定选择</button>
            </span>
          </div>
        </div>
      </div>

      <!-- 本地目录选择弹窗 -->
      <div id="srcOverlay" class="qr-overlay" hidden>
        <div class="qr-card" role="dialog" aria-modal="true" aria-label="选择本地目录" style="text-align:left">
          <button class="qr-close" data-onclick="closeSrcPicker()" aria-label="关闭">✕</button>
          <h3 style="text-align:center">选择本地目录</h3>
          <div class="termline" style="margin:0 0 10px">
            <span class="term-prompt">❯</span>
            <span class="term-path" id="srcCrumb">/</span>
            <span class="grow" style="flex:1"></span>
            <button class="btn btn-sm" data-onclick="srcGoUp()" id="srcUpBtn" disabled>上级</button>
          </div>
          <div class="table-wrap" style="max-height:280px;overflow-y:auto">
            <table id="srcTable" hidden>
              <thead><tr><th>目录</th></tr></thead>
              <tbody></tbody>
            </table>
          </div>
          <p class="empty-state" id="srcEmpty">加载中…</p>
          <div class="qr-foot" style="justify-content:space-between">
            <span class="muted" id="srcSel">未选择目录</span>
            <span style="display:flex;gap:var(--sp-2)">
              <button class="btn" data-onclick="closeSrcPicker()">取消</button>
              <button class="btn primary" data-onclick="srcConfirm()" id="srcConfirmBtn" disabled>确定选择</button>
            </span>
          </div>
        </div>
      </div>

      <div id="dupDetailDialog" class="qr-overlay" hidden>
        <div class="qr-card ui-dialog dup-detail-dialog" role="dialog" aria-modal="true" aria-labelledby="dupDetailTitle" aria-describedby="dupDetailMetric">
          <h3 id="dupDetailTitle">重复文件</h3>
          <p class="ui-dialog-desc" id="dupDetailMetric"></p>
          <div class="dup-dialog-list" id="dupDetailRows"></div>
          <div class="ui-dialog-actions"><button type="button" class="btn btn-sm" id="dupBatchBtn" data-onclick="openDupBatchDialog()">批量整理</button><button type="button" class="btn" id="dupDetailClose">关闭</button></div>
        </div>
      </div>

      <div id="dupBatchDialog" class="qr-overlay" hidden>
        <div class="qr-card ui-dialog dup-batch-dialog" role="dialog" aria-modal="true" aria-labelledby="dupBatchTitle">
          <h3 id="dupBatchTitle">批量整理</h3>
          <p class="ui-dialog-desc" id="dupBatchMetric"></p>
          <label class="muted" for="dupBatchStrategy" style="font-size:12px">保留策略</label>
          <select class="input" id="dupBatchStrategy" data-onchange="dupBatchRecompute()"></select>
          <div class="dup-dialog-list" id="dupBatchRows"></div>
          <div class="dup-batch-scope">
            <label><input type="radio" name="dupBatchScope" value="local" data-onchange="dupBatchScopeChanged()"> 仅删本地（网盘文件保留）</label>
            <label id="dupBatchCloudLabel"><input type="radio" name="dupBatchScope" value="cloud" data-onchange="dupBatchScopeChanged()"> 本地和网盘都删（联动删网盘）</label>
            <p class="muted" id="dupBatchCloudNote" hidden style="font-size:12px">当前未开启联动删网盘，无法连带删除网盘</p>
          </div>
          <label class="muted" for="dupBatchPhrase" style="font-size:12px">请输入「确认删除」以继续</label>
          <input class="input" id="dupBatchPhrase" style="width:100%;margin-top:var(--sp-2)" autocomplete="off" data-oninput="dupBatchValidate()">
          <p class="err" id="dupBatchHint" hidden></p>
          <div class="ui-dialog-actions">
            <button class="btn" id="dupBatchCancel">取消</button>
            <button class="btn btn-danger" id="dupBatchOk" disabled>删除</button>
          </div>
        </div>
      </div>

      <div id="dupGlobalDialog" class="qr-overlay" hidden>
        <div class="qr-card ui-dialog dup-global-dialog" role="dialog" aria-modal="true" aria-labelledby="dupGlobalTitle">
          <div class="dup-global-top">
          <h3 id="dupGlobalTitle">批量处理（全局）</h3>
          <p class="ui-dialog-desc" id="dupGlobalSummary"></p>
          <p class="err" id="dupGlobalDanger" hidden style="font-size:12px;margin:0"></p>
          <div class="dup-global-tools">
            <button class="btn btn-sm" type="button" data-onclick="dupGlobalSelectAll(true)">全选</button>
            <button class="btn btn-sm" type="button" data-onclick="dupGlobalSelectAll(false)">全不选</button>
            <button class="btn btn-sm" type="button" data-onclick="dupGlobalSelectClear()">只选建议明确的组</button>
            <span class="muted" style="font-size:12px">筛选</span>
            <button class="btn btn-sm" type="button" id="dupGlobalFilterAll" data-onclick="dupGlobalSetFilter('all')">全部</button>
            <button class="btn btn-sm" type="button" id="dupGlobalFilterManual" data-onclick="dupGlobalSetFilter('manual')">只看需人工判断</button>
            <button class="btn btn-sm" type="button" id="dupGlobalFilterClear" data-onclick="dupGlobalSetFilter('clear')">只看建议明确</button>
            <button class="btn btn-sm" type="button" id="dupGlobalTrimBtn" hidden data-onclick="dupGlobalTrimToLimit()">按顺序取前 50 条</button>
          </div>
          </div>
          <div class="dup-dialog-list dup-body" id="dupGlobalRows"></div>
          <div class="dup-global-foot">
          <div class="dup-batch-scope">
            <label><input type="radio" name="dupGlobalScope" value="local" data-onchange="dupGlobalScopeChanged()"> 仅删本地（网盘文件保留）</label>
            <label id="dupGlobalCloudLabel"><input type="radio" name="dupGlobalScope" value="cloud" data-onchange="dupGlobalScopeChanged()"> 本地和网盘都删（联动删网盘）</label>
            <p class="muted" id="dupGlobalCloudNote" hidden style="font-size:12px">当前未开启联动删网盘，无法连带删除网盘</p>
          </div>
          <label class="muted" for="dupGlobalPhrase" style="font-size:12px">请输入「确认删除」以继续</label>
          <input class="input" id="dupGlobalPhrase" style="width:100%;margin-top:var(--sp-2)" autocomplete="off" data-oninput="dupGlobalValidate()">
          <p class="err" id="dupGlobalHint" hidden></p>
          <div class="ui-dialog-actions">
            <button class="btn" id="dupGlobalCancel">取消</button>
            <button class="btn btn-danger" id="dupGlobalOk" disabled>删除</button>
          </div>
          </div>
        </div>
      </div>

      <!-- 网盘：位置 → 操作 → 列表 -->
      <section id="tab-drive" class="pane">
        <div class="tab-stack">
            <div class="page-head"><p class="page-desc">浏览网盘里的文件与目录；删除会进 115 回收站，可找回。</p></div>
          <div class="seg seg-nav">
            <button class="btn" data-onclick="goUp()" id="upBtn" disabled>
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 9 12 4l8 5"/><path d="M6 8v9a2 2 0 0 0 2 2h8a2 2 0 0 0 2-2V8"/></svg>
              上级
            </button>
            <div class="drive-path" id="crumb" aria-label="当前目录" title="/">/</div>
            <div class="toolbar">
              <button class="btn" data-onclick="openQr()" id="qrBtn" hidden>
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><path d="M14 14h3v3h-3zM20 14v.01M20 20h.01M14 20v.01M17 17h3"/></svg>
                扫码登录
              </button>
              <button class="btn" data-onclick="refreshDrive()">
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a9 9 0 1 1-2.6-6.3"/><path d="M21 3v6h-6"/></svg>
                刷新
              </button>
              <button class="btn" id="mkdirBtn" data-onclick="diskMkdirFlow()" aria-label="在当前目录新建文件夹">
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/><path d="M12 11v6M9 14h6"/></svg>
                新建文件夹
              </button>
            </div>
          </div>
          <div class="seg ui-card drive-list">
            <div class="skeleton skeleton-block" id="driveSkeleton" hidden></div>
            <div class="table-wrap">
              <table id="driveTable" class="table table-common" hidden>
                <thead><tr><th class="name-col">名称</th><th class="col-size num">大小</th><th class="col-mtime">修改时间</th><th class="ops"></th></tr></thead>
                <tbody></tbody>
              </table>
            </div>
            <div class="empty-state empty-no-data" id="driveEmpty" hidden>
              <div class="empty-title" id="driveEmptyTitle">空目录</div>
              <div class="empty-desc" id="driveEmptyDesc">当前目录没有可显示的内容</div>
            </div>
          </div>
          <div id="driveLinkSlot" class="drive-result-slot" hidden></div>
          <template id="driveLinkTemplate">
          <div class="card card-flush ui-card link-result-card" id="linkResultCard">
            <div class="card-header">
              <span id="linkResultName">取链结果</span>
              <span class="grow"></span>
              <button class="btn btn-sm" type="button" data-onclick="closeLinkResult(true)">关闭</button>
            </div>
            <div class="card-body">
              <div class="link-result-row">
                <input class="input" id="linkResultInput" type="text" readonly />
                <button class="btn btn-sm btn-primary" type="button" data-onclick="copyLinkResult()">复制</button>
              </div>
            </div>
          </div>
          </template>
        </div>
      </section>

      <!-- 上传：仪表带 + 唯一主操作 → 失败摘要 → 任务表 → 配对管理（低频折叠） -->
      <section id="tab-upload" class="pane" hidden>
        <div class="tab-stack">
            <div class="page-head">
              <p class="page-desc">把本地文件按配对上传到网盘，并生成 STRM。</p>
              <span class="grow"></span>
              <button class="btn btn-sm btn-danger" id="uploadFailBadge" hidden data-onclick="jumpToUploadFailures()">失败 <b id="uploadFailCount">0</b> 条</button>
            </div>
          <div class="seg ui-card upload-head">
            <div class="upload-top">
              <div class="stat-grid upload-statbar" id="uploadStats" role="status" aria-live="polite">
                <span class="up-dot" id="upDot" aria-hidden="true"></span>
                <span class="up-metric">进行中 <b id="upStatActive">0</b></span>
                <span class="up-sep" aria-hidden="true">·</span>
                <span class="up-metric" id="upMetricPending">待处理 <b id="upStatPending">0</b></span>
                <span class="up-sep" id="upSepPending" aria-hidden="true">·</span>
                <span class="up-metric" id="upMetricRisk" title="失败清单条数；下方「失败 N 项」可逐条重试">风险 <b id="upStatFail">0</b></span>
                <span class="grow"></span>
                <span class="up-watch muted" id="upStatWatch">未监听</span>
              </div>
              <button class="btn btn-sm primary upload-main-btn" id="uploadMainBtn" data-state="idle" data-onclick="onUploadMainAction(this)" title="立即扫描并上传全部待处理文件">
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 16V4"/><path d="m6 9 6-5 6 5"/><path d="M4 20h16"/></svg>
                <span class="um-label">立即上传全部</span>
              </button>
            </div>
            <div class="card card-flush ui-card upload-fails" id="uploadFailuresBox" hidden>
              <div class="upload-fails-summary">
                <span class="up-fails-title">失败 <span class="pill danger" id="upFailCount">0</span> 项</span>
                <span class="muted up-fails-first" id="upFailFirst"></span>
                <div class="upload-fails-tools">
                  <button class="btn btn-sm" id="upFailToggle" aria-expanded="false" data-onclick="toggleFailures()">查看全部</button>
                  <button class="btn btn-sm" data-onclick="retryAllFailures()">全部重试</button>
                </div>
              </div>
              <div class="upload-fails-body" id="upFailBody" hidden>
                <div class="table-wrap">
                  <table class="table" id="upFailTable">
                    <thead><tr><th class="col-file">文件</th><th class="col-reason">原因</th><th class="col-time">时间</th><th class="ops"></th></tr></thead>
                    <tbody id="upFailList"></tbody>
                  </table>
                </div>
                <div class="empty-state empty-no-match" id="upFailEmpty" hidden>
                  <div class="empty-title">还没有失败记录</div>
                  <div class="empty-desc">当前上传列表没有失败的条目。</div>
                </div>
              </div>
            </div>
            <div class="risk-bar" id="riskBar" hidden></div>
            <div class="ui-errorbar" id="uploadErrorBar" role="alert" hidden>
              <span class="ui-errorbar-msg"></span>
              <button class="btn btn-sm" data-onclick="retryErrorBar(this.dataset.retry)">重试</button>
            </div>
          </div>
          <div class="seg ui-card upload-tasks">
            <div class="table-wrap" id="taskWrap" hidden>
              <table class="table upload-task-table" id="taskTable">
                <thead>
                  <tr>
                    <th class="col-name">名称</th>
                    <th class="col-target task-col-target">目标</th>
                    <th class="col-status">状态</th>
                  </tr>
                </thead>
                <tbody id="taskList"></tbody>
              </table>
            </div>
            <div class="empty-state empty-no-data" id="taskEmpty" hidden>
              <div class="empty-title">还没有配对</div>
              <div class="empty-desc">有配对后，上传任务会显示在这里。</div>
            </div>
          </div>
          <div class="seg ui-card mapping-brief" id="mappingBrief">
            <div class="mapping-brief-main">
              <div class="mapping-brief-title">配对管理</div>
              <div class="muted" id="mappingBriefText">正在加载配对…</div>
            </div>
            <button class="btn btn-sm" id="mappingJump" data-onclick="gotoSettingsUpload()">去设置页管理配对</button>
          </div>
        </div>
      </section>

      <!-- 签到：状态 → 主操作 → 高级设置 -->
      <section id="tab-signin" class="pane" hidden>
        <div class="tab-stack">
            <div class="page-head"><p class="page-desc">每天自动签到，也可以手动补一次。</p></div>
          <div class="seg ui-card signin-status">
            <div class="signin-status-head">
              <div class="signin-status-title">今日签到</div>
              <span class="pill neutral" id="signinTodayState">—</span>
              <span class="pill info" id="signinRange">06:00-09:00</span>
              <span class="grow"></span>
              <button class="btn signin-cfg-toggle" id="signinCfgToggle" type="button" aria-expanded="false" data-onclick="toggleSigninCfg()"><span class="signin-cfg-label-full">自动签到设置</span><span class="signin-cfg-label-short">设置</span></button>
              <button class="btn primary" id="signinNowBtn" data-onclick="checkinNow()">
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="m5 13 4 4L19 7"/></svg>
                立即签到
              </button>
            </div>
            <div class="toolbar signin-meta" id="signinStats">
              <span>最近签到 <b id="signinLastAt">—</b></span>
              <span>最近结果 <span class="pill neutral" id="signinLastResult">—</span></span>
              <span class="signin-hint" id="signinAutoHint"></span>
            </div>
<div class="signin-cfg" id="signinCfg" hidden>
                <label class="signin-enable">
                  <input type="checkbox" id="checkinEnabled" data-onchange="markDirty('signin')">
                  <span class="muted">每日自动签到</span>
                </label>
                <input class="input mono signin-cfg-time" type="text" id="checkinTimeRange" placeholder="06:00-09:00"
                       title="24 小时制，格式 HH:MM-HH:MM，如 06:00-09:00；通知见「设置 → 通知」"
                       data-onchange="markDirty('signin')">
                <span class="muted" id="signinSavedAt" hidden></span>
                <button class="btn" id="signinSaveBtn" data-onclick="withBusy(this,()=>saveSigninCfg())">保存</button>
                <span class="muted signin-cfg-status" id="signinCfgStatus"></span>
              </div>
            <div class="ui-errorbar" id="signinErrorBar" role="alert" hidden>
              <span class="ui-errorbar-msg"></span>
              <button class="btn btn-sm" data-onclick="retryErrorBar(this.dataset.retry)">重试</button>
            </div>
          </div>
          <div class="seg ui-card card-flush signin-hist" id="signinHistCard">
            <div class="card-header">
              <span>最近签到记录</span>
              <span class="grow"></span>
              <span class="muted">最近 5 条</span>
            </div>
            <div class="table-wrap">
              <table class="table table-common" id="signinHistTable">
                <thead><tr><th class="col-when">时间</th><th>详情</th><th class="col-result">结果</th></tr></thead>
                <tbody id="signinHistBody"></tbody>
              </table>
            </div>
            <div class="empty-state empty-no-data" id="signinHistEmpty" hidden>
              <div class="empty-title">还没有签到记录</div>
              <div class="empty-desc">完成一次签到后，这里会显示最近记录。</div>
            </div>
          </div>
        </div>
      </section>

      <!-- STRM：状态与主操作 → 任务/配对列表 → 高级设置与危险区（保存行、「等你决定」常驻，不进折叠） -->
      <section id="tab-link" class="pane" hidden>
        <div class="tab-stack">
            <div class="page-head"><p class="page-desc">管理配对与 STRM 生成。删本地 STRM 是否连带清理网盘，在「设置」里控制。</p></div>
          <div class="seg seg-flat ui-card strm-pairs">
            <div id="strmList"></div>
            <div class="empty-state empty-no-data" id="strmEmpty" hidden>
              <div class="empty-title">还没有配对</div>
              <div class="empty-desc">点「添加配对」→ 选 115 目录 → 选输出目录 → 点「生成 STRM（全部）」。</div>
            </div>
            <div class="toolbar strm-pairs-actions">
              <button class="btn primary" id="strmAddBtn" data-onclick="addStrmCard()">
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg>
                添加配对
              </button>
            </div>
          </div>
          <div class="seg ui-card strm-head">
            <div class="strm-overview" id="strmOverview" aria-label="同步概览">
              <div class="so-cell so-time">
                <div class="so-label">上次同步</div>
                <div class="so-value" id="strmStatTime">—</div>
                <div class="so-sub" id="strmStatDuration" hidden></div>
              </div>
              <div class="so-cell so-result">
                <div class="so-label">结果</div>
                <div class="so-value">
                  <span class="pill neutral" id="strmStatResult">—</span><span class="so-err" id="strmStatErrors" hidden></span>
                </div>
              </div>
              <div class="so-cell so-change">
                <div class="so-label">变更</div>
                <div class="so-value" id="strmStatAddUpd">—</div>
              </div>
              <div class="so-cell so-clean">
                <div class="so-label">清理</div>
                <div class="so-value" id="strmStatDelSkip">—</div>
              </div>
              <button class="so-toggle" id="strmStatsToggle" type="button" aria-expanded="false" aria-controls="strmOverview" data-onclick="toggleStrmOverview()">明细</button>
            </div>
            <p class="strm-overview-empty" id="strmOverviewEmpty" hidden>还没有同步记录，点「生成 STRM（全部）」开始</p>
            <div class="toolbar strm-actions">
              <button class="btn" id="strmGenerateBtn" data-onclick="withBusy(this,()=>runStrmSync())">生成 STRM（全部）</button>
              <button class="btn" id="strmOnceBtn" data-onclick="toggleOnceCard('strmOnceCard')">临时生成一次</button>
              <button class="btn" id="strmRefreshBtn" data-onclick="refreshStrmPage()">刷新</button>
              <p class="seg-note strm-actions-note">STRM（播放文件，.strm）只在本地生成播放链接，媒体文件仍留在 115 网盘。<span id="strmHelp"></span></p>
            </div>
          <div id="strmJobArea">
            <div class="card card-flush ui-card" id="strmJobCard" hidden>
              <div class="card-header">
                <span class="pill info" id="strmJobState">任务</span>
                <span class="strm-job-text grow" id="strmJobText">等待任务…</span>
                <button class="btn btn-sm btn-danger" id="strmJobCancelBtn" data-onclick="withBusy(this,()=>cancelStrmJob())" hidden>中止</button>
              </div>
              <div class="card-body">
                <div class="progress"><div class="progress-fill" id="strmJobBar"></div></div>
              </div>
            </div>
            <div id="strmResult" hidden></div>
          </div>
            <div class="seg ui-card" id="strmOnceCard" hidden style="padding:var(--sp-4) 16px; margin-top:var(--sp-3)">
              <p class="seg-note" style="margin-bottom:var(--sp-3)">临时生成：把 115 目录里的片子一次生成到输出目录，不保存成配对。</p>
              <div class="field-row" style="align-items:center">
                <span class="muted" style="width:84px;flex:none">115 目录</span>
                <button class="btn" data-onclick="pickOnce('strm','src115')">选择 115 目录</button>
                <div style="flex:1;min-width:0" id="strmOnceSource"><span class="muted">未选择</span></div>
              </div>
              <div class="field-row" style="margin-top:var(--sp-3);align-items:center">
                <span class="muted" style="width:84px;flex:none">输出目录</span>
                <button class="btn" data-onclick="pickOnce('strm','tgtlocal')">选择输出目录</button>
                <div style="flex:1;min-width:0" id="strmOnceTarget"><span class="muted">未选择</span></div>
              </div>
              <div class="field-row" style="margin-top:var(--sp-4);justify-content:flex-end">
                <span class="muted" id="strmOnceResult" hidden></span>
                <button class="btn" data-onclick="toggleOnceCard('strmOnceCard')">关闭</button>
                <button class="btn" id="strmOnceRunBtn" data-onclick="withBusy(this,()=>runStrmOnce())" disabled>生成一次</button>
              </div>
            </div>
          </div>
        </div>
      </section>

      <!-- 设置：开关 → 连接配置 → 保存操作 -->
      <section id="tab-settings" class="pane" hidden>
        <div class="tab-stack settings-stack">
            <div class="page-head"><p class="page-desc">运行、连接、上传与清理规则都集中在这里。</p></div>
          <div class="settings-group ui-card">
            <header>运行</header>
            <div class="setting-row">
            <div class="setting-main">
            <div class="setting-label">主题 <span class="pill neutral" style="font-size:10px;margin-left:var(--sp-2)">即时生效，无需保存</span></div>
            <div class="setting-desc">亮色 / 暗色 / 跟随系统；跟随系统时随系统自动切换。</div>
            </div>
            <div class="setting-control">
            <div class="theme-pick" id="themePick" role="group" aria-label="主题">
            <button type="button" data-theme-pref="light" aria-pressed="false">亮色</button>
            <button type="button" data-theme-pref="dark" aria-pressed="false">暗色</button>
            <button type="button" data-theme-pref="system" aria-pressed="false">跟随系统</button>
            </div>
            </div>
            </div>
            <div class="setting-row">
              <div class="setting-main">
                <div class="setting-label">应用启用</div>
                <div class="setting-desc">关闭后不再自动登录、上传、签到和同步文件</div>
              </div>
              <div class="setting-control">
                <label class="switch" title="应用启用">
                  <input type="checkbox" id="cfgEnabled" data-onchange="markDirty('settings')">
                  <span class="track"></span>
                </label>
              </div>
            </div>
            <div class="setting-row">
              <div class="setting-main">
                <div class="setting-label">播放代理端口</div>
                <div class="setting-desc">播放地址对外使用的端口，默认 3667。外网播放需在路由器上放行该端口。</div>
              </div>
              <div class="setting-control">
                <input class="input mono" type="text" id="relayPortInput" placeholder="3667" style="width:96px" data-onchange="markDirty('settings')">
              </div>
            </div>
            <div class="setting-row save-row">
              <span class="grow"></span>
              <span class="muted" id="runCfgStatus"></span>
              <button class="btn" id="runSaveBtn" data-onclick="withBusy(this,()=>saveRunCfg())">保存运行</button>
            </div>
          </div>
          <div class="settings-group ui-card">
            <header>通知</header>
            <div class="setting-row">
              <div class="setting-main">
                <div class="setting-label">飞书通知</div>
                <div class="setting-desc">上传、签到、风控事件推送到飞书机器人</div>
              </div>
              <div class="setting-control">
                <label class="switch" title="飞书通知">
                  <input type="checkbox" id="cfgFeishuEnabled" data-onchange="markDirty('notify')">
                  <span class="track"></span>
                </label>
              </div>
            </div>
            <div class="setting-row">
              <div class="setting-main">
                <div class="setting-label">飞书机器人地址</div>
                <div class="setting-desc">机器人地址，已配置就留空不改</div>
              </div>
              <div class="setting-control" style="flex:0 1 260px;min-width:0">
                <input class="input" type="password" id="feishuWebhook" placeholder="已配置请留空" style="width:100%" data-onchange="markDirty('notify')">
              </div>
            </div>
            <div class="setting-row">
              <div class="setting-main">
                <div class="setting-label">签到结果通知</div>
                <div class="setting-desc">签到结束后推送结果，需先打开「飞书通知」并填好机器人地址</div>
              </div>
              <div class="setting-control">
                <label class="switch" title="签到结果通知">
                  <input type="checkbox" id="checkinNotify" data-onchange="markDirty('notify')">
                  <span class="track"></span>
                </label>
              </div>
            </div>
            <div class="ui-errorbar" id="settingsErrorBar" role="alert" hidden>
              <span class="ui-errorbar-msg"></span>
              <button class="btn btn-sm" data-onclick="retryErrorBar(this.dataset.retry)">重试</button>
            </div>
            <div class="setting-row save-row">
              <span class="grow"></span>
              <span class="muted" id="appCfgStatus"></span>
              <button class="btn" id="testNotifyBtn" data-onclick="testNotify()">发送测试通知</button>
              <button class="btn" id="appSaveBtn" data-onclick="withBusy(this,()=>saveNotifyCfg())">保存通知</button>
            </div>
          </div>
          <div class="settings-group ui-card" id="advUploadExt">
            <header>上传</header>
            <div class="setting-row">
              <div class="setting-main">
                <div class="setting-label">附属文件</div>
                <div class="setting-desc">一起上传字幕、海报等附属文件</div>
              </div>
              <div class="setting-control">
                <label class="switch" title="附属文件">
                  <input type="checkbox" id="uploadIncludeSidecars" data-onchange="markDirty('upload')">
                  <span class="track"></span>
                </label>
              </div>
            </div>
            
            <div class="setting-row">
              <div class="setting-main">
                <div class="setting-label" title="每传一个文件停多久、每批传几个，用来降低被限速的风险">上传节奏</div>
                <div class="setting-desc">每传一个文件停多久、每批传几个，用来降低被限速的风险</div>
              </div>
              <div class="setting-control">
                <select id="upRisk" data-onchange="markDirty('upload')" title="每传一个文件停多久、每批传几个，用来降低被限速的风险">
                  <option value="conservative">保守（6 秒/个 · 5 个/批）</option>
                  <option value="balanced">平衡（3 秒/个 · 10 个/批）</option>
                  <option value="aggressive">激进（1.5 秒/个 · 20 个/批）</option>
                </select>
              </div>
            </div>
            <div class="setting-row">
              <div class="setting-main">
                <div class="setting-label" title="与「上传节奏」分开设置，互不影响">115 访问频率</div>
                <div class="setting-desc">与「上传节奏」分开设置，互不影响</div>
              </div>
              <div class="setting-control">
                <select id="rateLimit" data-onchange="markDirty('upload')" title="与「上传节奏」分开设置，互不影响">
                  <option value="conservative">保守（最慢）</option>
                  <option value="balanced">均衡（推荐）</option>
                  <option value="fast">激进（最快）</option>
                </select>
              </div>
            </div>
            <div class="setting-row">
              <div class="setting-main">
                <div class="setting-label">媒体扩展名</div>
                <div class="setting-desc">哪些后缀的文件会上传并生成 STRM，用英文逗号分隔</div>
              </div>
              <div class="setting-control" style="flex:0 1 260px;min-width:0">
                <input class="input mono" type="text" id="mediaExtensions" placeholder=".mp4,.mkv,.ts,.iso,…" data-onchange="markDirty('upload')" style="width:100%">
              </div>
            </div>
            <div class="setting-row">
              <div class="setting-main">
                <div class="setting-label">附属文件扩展名</div>
                <div class="setting-desc">配合「附属文件」开关生效：这些后缀会一起上传、一起生成 STRM</div>
              </div>
              <div class="setting-control" style="flex:0 1 260px;min-width:0">
                <input class="input mono" type="text" id="sidecarExtensions" placeholder=".nfo,.jpg,.jpeg,.png,.srt,.ass,…" data-onchange="markDirty('upload')" style="width:100%">
              </div>
            </div>
            <div class="setting-row">
            <div class="setting-main">
            <div class="setting-label">身份冲突</div>
            <div class="setting-desc">可以和「联动删网盘」同时打开：正在重传的文件会被跳过，等传完再处理</div>
            </div>
            <div class="setting-control">
            <select id="upConflict" data-onchange="markDirty('upload')">
            <option value="ask">先询问（挂清单）</option>
            <option value="adopt">采用远端</option>
            <option value="reupload">重传覆盖</option>
            </select>
            </div>
            </div>
            <div class="mapping-manager" id="mappingManager">
              <div class="mapping-manager-body">
                <div class="table-wrap" id="mappingWrap" hidden>
                  <table class="table upload-map-table" id="mappingTable">
                    <thead>
                      <tr>
                        <th class="col-name">名称</th>
                        <th class="col-target">目标</th>
                        <th class="col-status">状态</th>
                        <th class="ops">操作</th>
                      </tr>
                    </thead>
                    <tbody id="mappingList"></tbody>
                  </table>
                </div>
                <div class="empty-state empty-no-data" id="uploadEmpty" hidden>
                  <div class="empty-title">还没有配对</div>
                  <div class="empty-desc">点下方「添加配对」，选好「本地目录 → 115 目录」，放进来的文件会自动上传。</div>
                </div>
                <div class="toolbar mapping-toolbar">
                  <span class="grow"></span>
                  <button class="btn btn-sm" data-onclick="addMappingCard()">
                    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 5v14M5 12h14"/></svg>
                    添加配对
                  </button>
                </div>
              </div>
            </div>
            <div class="setting-row save-row">
              <span class="grow"></span>
              <span class="muted" id="advExtResult"></span>
              <button class="btn" data-onclick="restoreDefaultExtensions()">恢复默认</button>
              <span class="muted" id="uploadCfgStatus"></span>
              <button class="btn btn-sm" id="mappingDiscardBtn" hidden data-onclick="discardMappingChanges()">放弃配对改动</button>
              <button class="btn" id="uploadSaveBtn" data-onclick="withBusy(this,()=>saveUploadCfg())">保存上传</button>
            </div>
          </div>
          <div class="settings-group ui-card adv-card strm-card" id="strmGenGroup">
            <header>STRM</header>
            <div class="setting-row">
              <div class="setting-main">
                <div class="setting-label">播放地址</div>
                <div class="setting-desc">STRM 里用的地址，不填会自动检测。只需填地址，端口沿用「播放代理端口」</div>
              </div>
              <div class="setting-control" style="flex:0 1 320px;min-width:0;flex-wrap:wrap">
                <input class="input mono" type="text" id="strmBaseUrl" placeholder="留空自动检测" title="留空自动检测；公网播放填外网可访问地址，如 https://nas.example.com" data-onchange="markDirty('strm')" style="width:100%">
                <div class="muted" id="strmRelayHint" style="font-size:12px"></div>
                <div class="muted" id="strmOutboundHint" style="font-size:12px"></div>
              </div>
            </div>
            <div class="setting-row">
              <div class="setting-main">
                <div class="setting-label">上传后生成 STRM</div>
                <div class="setting-desc">上传完会在各自的输出目录放一个很小的 STRM。</div>
              </div>
              <div class="setting-control">
                <label class="switch" title="上传后生成 STRM">
                  <input type="checkbox" id="upGenStrm" data-onchange="markDirty('strm')">
                  <span class="track"></span>
                </label>
              </div>
            </div>
            <div class="setting-row">
              <div class="setting-main">
                <div class="setting-label">上传后删除本地文件</div>
                <div class="setting-desc">删掉本地源文件且无法找回。本地目录不能与输出目录重叠，否则会反复上传</div>
              </div>
              <div class="setting-control">
                <label class="switch" title="上传后删除本地文件">
                  <input type="checkbox" id="upDelSrc" data-onchange="markDirty('strm')">
                  <span class="track"></span>
                </label>
              </div>
            </div>
            <div class="setting-row">
              <div class="setting-main">
                <div class="setting-label">只生成新增</div>
                <div class="setting-desc">开启：只处理新增和改过的并清理多余 STRM；关闭：只补齐缺失，不清理。</div>
              </div>
              <div class="setting-control">
                <label class="switch" title="只生成新增">
                  <input type="checkbox" id="strmIncremental" data-onchange="markDirty('strm')">
                  <span class="track"></span>
                </label>
              </div>
            </div>
            <div class="setting-row">
              <div class="setting-main">
                <div class="setting-label">复制字幕和海报</div>
                <div class="setting-desc">把字幕、海报和简介一起复制过去，播放器能直接认。</div>
              </div>
              <div class="setting-control">
                <label class="switch" title="复制字幕和海报">
                  <input type="checkbox" id="strmAddSubtitles" data-onchange="markDirty('strm')">
                  <span class="track"></span>
                </label>
              </div>
            </div>
            <div class="ui-errorbar" id="strmErrorBar" role="alert" hidden>
              <span class="ui-errorbar-msg"></span>
              <button class="btn btn-sm" data-onclick="retryErrorBar(this.dataset.retry)">重试</button>
            </div>
            <div class="setting-row save-row">
              <span class="grow"></span>
              <span class="muted" id="strmCfgStatus"></span>
              <button class="btn" id="strmSaveBtn" data-onclick="withBusy(this,()=>saveStrmCfg())">保存 STRM</button>
            </div>
            
          </div>
          <div class="settings-group ui-card danger-zone">
            <header>删除与清理</header>
            <div class="setting-row strm-guard" id="strmReverseRow">
              <div class="setting-main">
                <div class="strm-reverse-head" title="删掉本地 STRM，网盘对应的媒体文件和它的字幕、海报会一起删（进 115 回收站，能找回）；同目录的剧集封面只在这个目录一集不剩时才清；程序自己删的会跳过。">
                  <span class="strm-reverse-title">联动删网盘</span>
                  <span class="pill" id="strmReverseBadge">已关闭</span>
                </div>
                <div class="muted strm-reverse-desc" id="strmReverseDesc">关闭：删本地 STRM 不会动网盘文件。</div>
                <div class="strm-pending-line">
                  <button class="btn btn-sm" id="strmPendingBtn" data-onclick="openStrmPending()" disabled>暂无待处理</button>
                </div>
                <div class="muted strm-last-run" id="strmLastRun" title="上次处理：暂无记录">上次处理：暂无记录</div>
              </div>
              <div class="setting-control">
                <label class="switch" title="开：删本地 STRM 时同时删网盘对应文件（进 115 回收站，可找回）；关：只记日志不动网盘">
                  <input type="checkbox" id="strmReverseSwitch" data-onchange="onStrmReverseToggle()">
                  <span class="track"></span>
                </label>
              </div>
            </div>

            
            
                      <div class="setting-row">
            <div class="setting-main">
            <div class="setting-label">热更后自动清理备份</div>
            <div class="setting-desc">每次热更重启后自动删掉过期备份（热更备份留最近 5 份、手动备份留最近 3 份）和明确没用的遗留文件（旧日志、旧版本标记、旧安装包）。<b>只删备份，绝不碰数据文件。</b></div>
            </div>
            <div class="setting-control">
            <label class="switch" title="热更后自动清理备份">
            <input type="checkbox" id="cleanupAfterHotfix" data-onchange="toggleCleanupAfterHotfix(this)">
            <span class="track"></span>
            </label>
            </div>
            </div>
          </div>
          <div class="settings-group ui-card">
            <header>关于</header>
            <div class="setting-row">
              <div class="setting-main">
                <div class="setting-label">版本</div>
                <div class="setting-desc"><span id="appVersion">v2.1.0</span></div>
              </div>
              <div class="setting-control">
                <button class="btn btn-sm" id="hotfixMiniBtn" data-onclick="hotfixMiniClick()" title="检查并应用功能更新（免 fpk）">检查功能更新</button>
              </div>
            </div>
            <div class="setting-row">
              <div class="setting-main">
                <div class="setting-desc muted" id="hotfixMiniStatus" hidden></div>
              </div>
            </div>
          </div>
          <div class="settings-savebar" id="settingsSaveBar" hidden>
            <span class="muted" id="settingsDirtyHint">全部更改已保存</span>
            <span class="grow"></span>
            <button class="btn primary" id="saveAllBtn" type="button" data-onclick="withBusy(this,()=>saveAllCfg())" disabled>保存全部更改</button>
          </div>
        </div>
      </section>

      <!-- 日志页：纯运行日志流。逐条展示（小时分隔条），四列网格，底部吸附最新、上滚暂停跟随。 -->
      <section id="tab-records" class="pane" hidden>
        <div class="page-head"><p class="page-desc">查看应用全部运行过程与操作记录；按运行/操作、级别、来源筛选。</p></div>
        <div id="lv2Root">
          <div class="lv2-toolbar">
            <div class="lv2-seg" id="lv2Kind" role="group" aria-label="运行或操作">
              <button data-v="all" class="on">全部</button><button data-v="run">运行</button><button data-v="op">操作</button>
            </div>
            <div class="lv2-seg" id="lv2Level" role="group" aria-label="级别">
              <button data-v="all" class="on">全部</button><button data-v="info">INFO</button><button data-v="warn">WARN</button><button data-v="error">ERROR</button><button data-v="debug">DEBUG</button>
            </div>
            <div class="lv2-seg" id="lv2Source" role="group" aria-label="来源">
              <button data-v="all" class="on">全部</button><button data-v="SYSTEM">系统</button><button data-v="UPLOAD">上传</button><button data-v="STRM">STRM</button><button data-v="SYNC">同步</button><button data-v="WATCH">监听</button><button data-v="LINK">取链</button><button data-v="CHECKIN">签到</button><button data-v="DUP">查重</button><button data-v="RISK">风控</button><button data-v="CONFIG">配置</button>
            </div>
            <span class="search-input" style="width:260px;max-width:100%"><svg class="search-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg><input class="lv2-search" id="lv2Search" type="search" placeholder="搜索消息…"><button type="button" class="search-clear" hidden aria-label="清除搜索">×</button></span>
            <button class="btn btn-sm" id="lv2LiveBtn">暂停</button>
            <button class="btn btn-sm" id="lv2ExportBtn">导出</button>
            <button class="btn btn-sm btn-danger" id="lv2ClearBtn">清空</button>
          </div>
          <div class="lv2-overview" aria-label="日志概览">
            <div class="lv2-ov" title="日志记录中的真实总条数"><span class="lv2-ov-num" id="lv2OvTotal">0</span><span class="lv2-ov-label">全部日志</span></div>
            <div class="lv2-ov is-run" title="按当前已加载的日志统计"><span class="lv2-ov-num" id="lv2OvRun">0</span><span class="lv2-ov-label">自动运行（已加载）</span></div>
            <div class="lv2-ov is-op" title="按当前已加载的日志统计"><span class="lv2-ov-num" id="lv2OvOp">0</span><span class="lv2-ov-label">手动操作（已加载）</span></div>
            <div class="lv2-ov is-warn" title="按当前已加载的日志统计"><span class="lv2-ov-num" id="lv2OvWarn">0</span><span class="lv2-ov-label">警告 / 错误（已加载）</span></div>
          </div>
          <p class="seg-note" id="lv2Degraded" hidden style="color:#e5a00d">历史日志迁移未完成，当前仅显示新日志。</p>
          <div class="lv2-card ui-card">
            <div class="lv2-head">
              <span>显示 <b id="lv2Shown">0</b> 条 / 缓冲 <b id="lv2Total">0</b> 条 <span id="lv2Badge" class="lv2-badge">LIVE</span></span>
              <span class="lv2-switch-wrap"><span>自动滚动</span>
                <button type="button" role="switch" aria-checked="true" aria-label="自动滚动" id="lv2Auto" class="lv2-switch is-on" data-onclick="lv2ToggleAuto()"><span class="lv2-knob"></span></button>
              </span>
            </div>
            <div class="lv2-body" id="lv2Body" aria-live="polite" aria-relevant="additions"><div class="lv2-skeleton"><i></i><i></i><i></i><i></i><i></i><i></i><i></i><i></i></div></div>
          </div>
          <div class="lv2-foot"><span>覆盖上传 / STRM / 同步 / 监听 / 签到 / 查重 / 配置等运行与操作 · 「全部日志」为记录总数，缓冲最多 1500 条</span><span>每 2 秒拉取新内容 · 写入 logs/app.log</span></div>
        </div>
        <div class="tab-stack records-stack">
          <div class="log-head page-head">
          <div class="log-toolbar-main" id="recordsToolbar">
            <span class="log-title">运行日志</span>
            <span class="muted log-title-sub">· 服务器时间（+08:00）</span>
            <span class="muted" id="logLoadedNote"></span>
            <span class="grow"></span>
            <button class="btn btn-sm" id="warnPlusBtn" aria-pressed="false" data-onclick="toggleWarnPlus()">仅警告及以上</button>
            <button class="btn btn-sm" data-onclick="pollLog()">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a9 9 0 1 1-2.6-6.3"/><path d="M21 3v6h-6"/></svg>
              刷新
            </button>
            <button class="btn btn-sm btn-danger" id="clearLogsBtn" data-onclick="withBusy(this,()=>clearLogs())">清空日志</button>
          </div>
          <div class="log-overview" id="logOverview">
            <span class="log-overview-scope">最近 <b id="logOverviewScope">200</b> 条</span>
            <span class="log-overview-done">完成 <b id="logOverviewDone">0</b></span>
            <span class="log-overview-skip">跳过 <b id="logOverviewSkip">0</b></span>
            <span class="log-overview-err">失败 <b id="logOverviewErr">0</b></span>
            <button class="log-overview-go link-btn" type="button" data-onclick="showLogFilterFailed()" aria-label="只看失败">只看失败 →</button>
          </div>
          <div class="log-quick" role="group" aria-label="结果筛选">
            <button class="btn btn-sm log-quick-btn is-on" data-log-result="ALL" data-onclick="setLogResult('ALL')">全部</button>
            <button class="btn btn-sm log-quick-btn" data-log-result="done" data-onclick="setLogResult('done')">完成</button>
            <button class="btn btn-sm log-quick-btn" data-log-result="skipped" data-onclick="setLogResult('skipped')">跳过</button>
            <button class="btn btn-sm log-quick-btn" data-log-result="failed" data-onclick="setLogResult('failed')">失败</button>
          </div>
          
          <div class="log-filter-chips">
            
            <details class="fold log-more">
              <summary>更多筛选</summary>
              <label class="log-chip">
                <span class="muted">级别</span>
                <select id="logLevelSel" class="input" data-onchange="setLogLevel(this.value, true)">
                  <option value="ALL">全部</option>
                  <option value="WARN+">警告及以上</option>
                  <option value="ERROR">仅错误</option>
                </select>
              </label>
              <label class="log-chip">
                <span class="muted">来源</span>
              <select id="logSourceSel" class="input" data-onchange="reloadLogStream()">
                <option value="">全部</option>
                <option value="UPLOAD">上传</option><option value="STRM">STRM</option><option value="WATCH">监听</option><option value="RISK">风控</option>
                <option value="CONFIG">配置</option><option value="LINK">取链</option><option value="CHECKIN">签到</option><option value="SYSTEM">系统</option>
              </select>
            </label>
            <label class="log-chip">
              <span class="muted">时间</span>
              <button class="btn btn-sm" id="logGroupToggle" aria-pressed="false" data-onclick="toggleLogGroup(this)">按任务分组</button>
              <div class="log-more-actions">
                <button class="btn btn-sm" data-onclick="pollLog()">刷新</button>
                <button class="btn btn-sm btn-danger" data-onclick="withBusy(this,()=>clearLogs())">清空日志</button>
              </div>
              <select id="logRangeSel" class="input" data-onchange="reloadLogStream()">
                <option value="all">全部</option>
                <option value="today">今天</option>
                <option value="3d">近 3 天</option>
              </select>
              </label>
            </details>
            <div class="ui-errorbar log-error-layer" role="alert">
              <span class="err ui-errorbar-msg" id="logError" hidden></span>
              <button class="btn btn-sm" id="logRetryBtn" hidden data-onclick="pollLog()">重试</button>
            </div>
          </div>
          </div>
          <div class="log-list-wrap">
            <div class="records-timeline" id="recordsTimeline"></div>
          </div>
          <div id="logSkeleton" aria-hidden="true">
            <div class="skeleton skeleton-line"></div>
            <div class="skeleton skeleton-line"></div>
            <div class="skeleton skeleton-line"></div>
            <div class="skeleton skeleton-line"></div>
            <div class="skeleton skeleton-line"></div>
          </div>
          <div class="log-empty-block" id="logEmptyBlock" hidden>
            <div class="log-empty-icon" aria-hidden="true">☰</div>
            <p class="empty-state" id="timelineEmpty">还没有日志</p>
            <button class="btn btn-sm" id="clearLogFilterBtn" hidden data-onclick="clearLogFilters()">重置筛选</button>
          </div>
          <div class="log-follow-bar" id="logFollowBar" hidden>
            <button class="btn btn-sm primary" id="logNewBtn" data-onclick="scrollLogToBottom()">回到最新 ↓</button>
          </div>        </div>
      </section>

      <section id="tab-dup" class="pane" hidden>
        <div class="tab-stack dup-list-stack">
            <div class="page-head dup-head">
            <p class="page-desc">找出重复的 STRM，按组处理。</p>
            <span class="grow"></span>
            <button class="btn primary" id="dupScanBtn" data-onclick="withBusy(this,()=>runDupScan())">开始扫描</button>
            <button class="btn" id="dupGlobalBtn" disabled data-onclick="openDupGlobalDialog()">批量处理</button>
            <details class="fold" id="dupMore">
              <summary>维护</summary>
              <div class="page-more-items">
                <button class="btn btn-sm" id="dupClearHistoryBtn" data-onclick="clearDupHistory()">清空查重历史</button>
              </div>
            </details>
            <div class="ui-errorbar" id="dupErrorBar" role="alert" hidden>
              <span class="ui-errorbar-msg"></span>
              <button class="btn btn-sm" data-onclick="retryErrorBar(this.dataset.retry)">重试</button>
            </div>
          </div>
          <details class="fold dup-orphans" id="dupOrphanLedger" hidden>
            <summary><span id="dupOrphanLedgerNote"></span> <span class="dup-orphans-toggle">查看</span></summary>
            <ul class="dup-orphans-samples" id="dupOrphanLedgerSamples"></ul>
            <div class="dup-orphans-actions">
              <button class="btn btn-sm" id="dupOrphanPruneBtn" type="button" data-onclick="dismissDupOrphans()">删除失效记录</button>
              <span class="muted" id="dupOrphanPruneResult"></span>
            </div>
          </details>
          <details class="fold dup-orphans" id="dupSuppress" hidden data-ontoggle="onDupSuppressToggle(this)">
            <summary><span id="dupSuppressNote">排除清单</span> <span class="dup-orphans-toggle">查看</span></summary>
            <p class="muted" id="dupSuppressIntro" style="margin:var(--sp-2) 0 0 0;font-size:12px">这里是被删除过的 STRM 记录：有它在，同步时不会再把这些文件生成回来，也不会再出现在查重提示里。移除记录不会删除网盘文件。</p>
            <div class="field-row" id="dupSuppressTools" style="margin-top:var(--sp-2);gap:var(--sp-2);align-items:center">
              <span class="search-input" style="flex:1 1 220px;min-width:0"><svg class="search-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg><input id="dupSuppressSearch" type="search" placeholder="按路径筛选…" data-oninput="renderDupSuppressList()"><button type="button" class="search-clear" hidden aria-label="清除搜索">×</button></span>
              <span class="muted" id="dupSuppressCount" style="font-size:12px"></span>
              <span class="grow"></span>
              <button class="btn btn-sm btn-danger" id="dupSuppressClearBtn" type="button" data-onclick="clearDupSuppress()" disabled>清空</button>
            </div>
            <ul id="dupSuppressList" style="margin:var(--sp-2) 0 0 0;padding:0;list-style:none"></ul>
          </details>
          <div class="seg ui-card seg-flat dup-list">
            <div class="dup-body" id="dupGroups">
              <p class="empty-state">还没有查重结果。点「开始扫描」查找重复的 STRM。</p>
            </div>
          </div>
          <div class="dup-recent" id="dupRecent" aria-live="polite"></div>
          <div class="seg seg-flat" id="dupAuditBox" hidden>
            <div class="dup-actions">
              <b>处理列表</b><span class="muted" id="dupQueueMeta">每 2 秒自动刷新</span><span class="grow"></span>
              <button class="btn btn-sm" data-onclick="loadDupQueue()">刷新</button>
            </div>
            <div id="dupQueueActive" class="dup-queue-active"></div>
            <div id="dupQueueNote" class="dup-queue-note" hidden></div>
            <div id="dupAuditList" class="dup-queue-history"><p class="empty-state">还没有记录</p></div>
          </div>
        </div>
      </section>

    </div>
  </div>
</div>

            <div class="dialog-backdrop" id="strmPendingDialog" hidden data-onclick="if(event.target===this) closeStrmPending()">
              <div class="dialog dialog-lg" role="dialog" aria-modal="true" aria-labelledby="strmPendingTitle">
                <div class="dialog-head">
                  <span id="strmPendingTitle">待处理</span>
                  <span class="grow" style="flex:1"></span>
                  <button class="btn btn-sm" data-onclick="closeStrmPending()">关闭</button>
                </div>
                <div class="dialog-body" id="strmPendingBody"></div>
                <div class="dialog-foot">
                  <button class="btn btn-sm" data-onclick="strmPendingRetryQueued(this)">重试没删成的</button>
                  <span class="grow" style="flex:1"></span>
                  <button class="btn btn-sm" data-onclick="strmPendingForceCleanup(this)">清理多余 STRM</button>
                </div>
              </div>
      </div>


      <!-- 自绘确认弹窗：替换浏览器原生 prompt，默认焦点在取消，Esc 取消，Tab 焦点陷阱 -->
      <div id="uiDialog" class="qr-overlay" hidden>
        <div class="qr-card ui-dialog" role="dialog" aria-modal="true" aria-labelledby="uiDialogTitle" aria-describedby="uiDialogDesc">
          <h3 id="uiDialogTitle">确认操作</h3>
          <p class="ui-dialog-desc" id="uiDialogDesc"></p>
          <div id="uiDialogPreview" hidden style="margin:var(--sp-2) 0;padding:8px 10px;border:1px solid var(--border);border-radius:8px;background:var(--surface);font-size:12px;max-height:180px;overflow:auto"></div>
          <label class="muted" for="uiDialogInput" id="uiDialogLabel" style="font-size:12px">请输入确认口令</label>
          <input class="input" id="uiDialogInput" style="width:100%;margin-top:var(--sp-2)" autocomplete="off">
          <p class="err" id="uiDialogHint" hidden></p>
          <div class="ui-dialog-actions">
            <button class="btn" id="uiDialogCancel">取消</button>
            <button class="btn btn-danger" id="uiDialogOk">确定</button>
          </div>
        </div>
      </div>

      <!-- 名称输入弹窗（新建文件夹 / 重命名共用；Esc 取消、Tab 焦点陷阱、就地校验） -->
      <div id="nameDialog" class="qr-overlay" hidden>
        <div class="qr-card ui-dialog" role="dialog" aria-modal="true" aria-labelledby="nameDialogTitle" aria-describedby="nameDialogDesc">
          <h3 id="nameDialogTitle">新建文件夹</h3>
          <p class="ui-dialog-desc" id="nameDialogDesc"></p>
          <label class="muted" for="nameDialogInput" id="nameDialogLabel" style="font-size:12px">名称</label>
          <input class="input" id="nameDialogInput" style="width:100%;margin-top:var(--sp-2)" autocomplete="off" maxlength="200">
          <p class="err" id="nameDialogHint" hidden></p>
          <div class="ui-dialog-actions">
            <button class="btn" id="nameDialogCancel">取消</button>
            <button class="btn primary" id="nameDialogOk">确定</button>
          </div>
        </div>
      </div>
</template>

<script setup>
import { onMounted } from 'vue'

onMounted(async () => {
  // Vue 挂载完 DOM 后再加载旧版脚本，保持原有 getElementById / 事件绑定行为。
  await import('./legacy.js')
})
</script>
