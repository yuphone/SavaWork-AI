# demo 页面模块：独立解析服务的页面小 demo，只测解析功能，不接主服务
# 页面风格复用原型橙色系与 ghost/primary 按钮样式，不自创一套
# 页面流程：选文件、选档位（自动或指定）、点开始解析、看预检与结果、下载结果 ZIP

# demo 页面 HTML 全文，内联样式与脚本，无外部依赖，离线可用
DEMO_HTML: str = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>随应AI MinerU 解析 demo</title>
<style>
  /* 页面基础：浅色底、深色字，与原型一致 */
  body { margin:0; font-family:-apple-system,"PingFang SC","Microsoft YaHei",sans-serif; background:#faf7f2; color:#26221d; }
  /* 内容容器：限宽居中 */
  .wrap { max-width:960px; margin:0 auto; padding:32px 20px 64px; }
  /* 标题 */
  h1 { font-size:24px; margin:0 0 8px; }
  /* 说明文字 */
  .sub { color:#7a7264; margin:0 0 24px; line-height:1.6; }
  /* 卡片 */
  .card { background:#fff; border:1px solid #eadfce; border-radius:14px; padding:20px; margin-bottom:16px; }
  /* 表单行 */
  .row { display:flex; gap:12px; flex-wrap:wrap; align-items:center; }
  /* 主按钮：原型 primary 橙色 */
  .primary { background:#e8762d; color:#fff; border:1px solid #e8762d; border-radius:999px; padding:9px 22px; font-size:15px; cursor:pointer; }
  .primary:disabled { opacity:.55; cursor:wait; }
  /* 次按钮：原型 ghostBtn 白底描边 */
  .ghostBtn { background:#fff; color:#26221d; border:1px solid #d8cbb6; border-radius:999px; padding:9px 22px; font-size:15px; cursor:pointer; text-decoration:none; display:inline-block; }
  /* 下拉与文件选择 */
  select, input[type=file] { font-size:15px; padding:8px; }
  /* 状态行 */
  .status { margin-top:14px; line-height:1.7; white-space:pre-wrap; }
  /* 结果 Markdown 区 */
  pre.md { background:#fbf8f3; border:1px solid #eadfce; border-radius:10px; padding:16px; max-height:520px; overflow:auto; white-space:pre-wrap; word-break:break-word; line-height:1.65; }
  /* 进度条外框 */
  .barWrap { margin-top:14px; background:#f3ead9; border-radius:999px; height:14px; overflow:hidden; }
  /* 进度条填充：原型橙色，宽度按阶段百分比过渡 */
  .barFill { height:100%; width:0; background:#e8762d; border-radius:999px; transition:width .6s ease; }
  /* 隐藏工具类 */
  .hidden { display:none; }
</style>
</head>
<body>
<div class="wrap">
  <h1>随应AI MinerU 解析 demo</h1>
  <p class="sub">独立解析服务测试页：选一份文件，点开始解析，看预检定性、实际档位、耗时与 Markdown 结果。支持 PDF、Word、PPT、Excel、TXT、Markdown 与图片。</p>
  <div class="card">
    <div class="row">
      <input type="file" id="fileInput">
      <select id="tierSelect">
        <option value="auto">自动选档（预检）</option>
        <option value="flash">flash 极速</option>
        <option value="basic">basic 基础</option>
        <option value="standard">standard 标准</option>
        <option value="advanced">advanced 高级</option>
      </select>
      <button class="primary" id="parseBtn" type="button">开始解析</button>
      <button class="ghostBtn" id="healthBtn" type="button">检查 MinerU 健康</button>
    </div>
    <div class="barWrap hidden" id="barWrap"><div class="barFill" id="barFill"></div></div>
    <div class="status" id="statusBox">还没开始。先选文件，再点开始解析。</div>
  </div>
  <div class="card hidden" id="resultCard">
    <div class="row">
      <strong>解析结果 Markdown</strong>
      <a class="ghostBtn hidden" id="zipLink" href="#">下载结果 ZIP</a>
    </div>
    <pre class="md" id="markdownBox"></pre>
  </div>
</div>
<script>
  // 页面元素引用
  const fileInput = document.getElementById('fileInput');
  const tierSelect = document.getElementById('tierSelect');
  const parseBtn = document.getElementById('parseBtn');
  const healthBtn = document.getElementById('healthBtn');
  const statusBox = document.getElementById('statusBox');
  const resultCard = document.getElementById('resultCard');
  const markdownBox = document.getElementById('markdownBox');
  const zipLink = document.getElementById('zipLink');
  const barWrap = document.getElementById('barWrap');
  const barFill = document.getElementById('barFill');

  // 健康检查：调适配层健康接口，显示 MinerU 本体状态
  healthBtn.addEventListener('click', async () => {
    statusBox.textContent = '正在检查 MinerU 本体……';
    try {
      const resp = await fetch('/api/health');
      const data = await resp.json();
      statusBox.textContent = '健康检查结果：' + JSON.stringify(data, null, 2);
    } catch (err) {
      statusBox.textContent = '健康检查失败：' + err;
    }
  });

  // 开始解析：上传文件与档位，等结果回来展示
  parseBtn.addEventListener('click', async () => {
    const file = fileInput.files[0];
    if (!file) { statusBox.textContent = '先选一份文件。'; return; }
    parseBtn.disabled = true;
    resultCard.classList.add('hidden');
    statusBox.textContent = '正在解析 ' + file.name + '，大文件或扫描件要等一会儿，不要关页面……';
    const form = new FormData();
    form.append('file', file);
    form.append('tier', tierSelect.value);
    barWrap.classList.remove('hidden');
    barFill.style.width = '5%';
    try {
      // 提交任务拿 jobId，再每秒轮询进度
      const resp = await fetch('/api/parse', { method: 'POST', body: form });
      const submitted = await resp.json();
      if (!resp.ok) {
        statusBox.textContent = '提交失败：' + (submitted.message || JSON.stringify(submitted));
        barWrap.classList.add('hidden');
        return;
      }
      let data = null;
      while (true) {
        await new Promise(r => setTimeout(r, 1000));
        const jobResp = await fetch('/api/jobs/' + submitted.jobId);
        const job = await jobResp.json();
        barFill.style.width = job.percent + '%';
        statusBox.textContent = '正在解析 ' + file.name + '：' + job.stageLabel + '（' + job.percent + '%），已等待 ' + job.elapsedSeconds + ' 秒，不要关页面……';
        if (job.done) {
          if (job.error) {
            statusBox.textContent = '解析失败：' + job.error.message + '（已等待 ' + job.elapsedSeconds + ' 秒）';
            return;
          }
          data = job.result;
          break;
        }
      }
      const lines = [
        '文件：' + data.fileName,
        '预检定性：' + data.preflight.documentKind + '，建议档位 ' + data.preflight.suggestedTier,
        '预检理由：' + data.preflight.reasons.join('；'),
        '请求档位：' + data.requestedTier + '，实际档位：' + (data.actualTier || '未知'),
        '状态：' + data.status + '，MinerU 耗时毫秒：' + (data.durationMs ?? '未知') + '，版本：' + (data.parserVersion || '未知'),
        '结果包文件：' + data.zipEntries.map(e => e.name + '(' + e.size + 'B)').join('、'),
      ];
      statusBox.textContent = lines.join('\\n');
      markdownBox.textContent = data.markdown || '(Markdown 为空，看结果 ZIP 里的结构化 JSON)';
      if (data.resultZipUrl) {
        zipLink.href = data.resultZipUrl;
        zipLink.classList.remove('hidden');
      } else {
        zipLink.classList.add('hidden');
      }
      resultCard.classList.remove('hidden');
    } catch (err) {
      statusBox.textContent = '请求失败：' + err;
    } finally {
      parseBtn.disabled = false;
    }
  });
</script>
</body>
</html>
"""
