/**
 * Markdown 渲染与 HTML 转义工具：AI 回答、知识库内容等不可信文本进入界面的唯一通道。
 * 安全原则是代码内容只转义、不删除、不执行：脚本类内容转义为纯文本显示，
 * 原文完整保留供 AI 分析与员工核对；消毒只作用于渲染层，绝不回写或截断原文。
 */
import DOMPurify from 'dompurify'
import MarkdownIt from 'markdown-it'

/**
 * 全局共用的 Markdown 解析器实例（无状态，可复用，避免每次渲染重建）。
 * html: false 关闭原始 HTML 直通，源码里的标签一律转义显示；
 * linkify: true 把裸链接自动识别为可点链接；breaks: true 让单个换行即换行，
 * 符合聊天回答的书写习惯。
 */
const md = new MarkdownIt({ html: false, linkify: true, breaks: true })

/**
 * 把 Markdown 源码渲染为可安全注入页面的 HTML。
 * 两道防线：markdown-it 先转义原始 HTML，渲染结果再经 DOMPurify 消毒，
 * 任一层漏过危险标记，另一层仍能挡住脚本执行。
 * @param source Markdown 原文（如 AI 回答正文），不做任何删改。
 * @returns 消毒后的 HTML 字符串；无 DOM 环境（单元测试等）时返回转义后的渲染结果，
 *          因 html: false 已保证其中不含可执行的原始 HTML。
 */
export function renderMarkdown(source: string): string {
  // html：markdown-it 的渲染结果，此时源码中的标签已被转义为实体
  const html = md.render(source)
  // DOMPurify 需要 DOM 环境；无 DOM 时 markdown-it 的转义结果本身已不含可执行 HTML
  return typeof window === 'undefined' ? html : DOMPurify.sanitize(html)
}

/**
 * 把任意纯文本转义为可安全嵌入 HTML 的文本：五个危险字符全部换成实体，
 * 供不走 Markdown、直接拼 HTML 的场景（如代码原文展示）使用。
 * 注意 & 必须最先替换，否则后替换产生的实体会被再次转义成乱码。
 * @param text 待转义的原文，内容不删改、仅换写法。
 * @returns 转义后的文本，浏览器显示时与原文逐字一致，但不会被当作标签或属性解析。
 */
export function escapeHtml(text: string): string {
  return text
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;')
}
