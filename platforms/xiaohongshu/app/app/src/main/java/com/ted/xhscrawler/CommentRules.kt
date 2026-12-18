package com.ted.xhscrawler

/**
 * 与 Android 无关的一条节点记录。
 *
 * 解析规则全部建立在 NodeRec 上（见 CommentRules），这样离线单元测试
 * 可以直接用真机采样到的 bounds/文案构造树，不必拉起无障碍服务。
 */
data class NodeRec(
    val index: Int,
    val parent: Int,
    val cls: String,
    val rid: String,
    val text: String,
    val desc: String,
    val left: Int,
    val top: Int,
    val right: Int,
    val bottom: Int,
    val clickable: Boolean,
    val scrollable: Boolean
) {
    val readable: String get() = text.ifEmpty { desc }
    val height: Int get() = bottom - top
    val width: Int get() = right - left
    val cx: Int get() = (left + right) / 2
    val cy: Int get() = (top + bottom) / 2
}

/** 一条解析出来的评论。parentKey 只对二级回复有意义。 */
data class CommentItem(
    val level: Int,
    val author: String,
    val content: String,
    val meta: String,
    val likeText: String,
    val parentKey: String,
    val top: Int,
    val left: Int
) {
    val key: String get() = "$level|$author|$content|$meta"
}

/** 一个「展开 N 条回复」入口。parentKey 是它上面最近的那条一级评论。 */
data class ExpandButton(
    val text: String,
    val count: Int,
    val parentKey: String,
    val top: Int,
    val index: Int
) {
    val key: String get() = "$parentKey|$count|$text"
}

data class CommentScan(
    val total: Int?,
    val items: List<CommentItem>,
    val expands: List<ExpandButton>,
    /** 本屏最后一条一级评论；下一页第一条若是二级回复，用它接上父子关系。 */
    val lastLevel1Key: String
)

/**
 * 评论页解析规则。
 *
 * 真机结构（1080px 宽）：
 * - 一级评论容器 LinearLayout [0,636][1080,980] clickable，作者 TextView x=192；
 * - 二级回复容器左缩进 164，作者 x=288；
 * - 作者下一行是正文，再下一行是 `05-28 湖南 回复`，右侧 x≈897 是点赞数；
 * - 「展开 4 条回复」在评论容器之外、整行 LinearLayout 里，文本 x=259。
 *
 * 因此按「作者节点的左缩进」分层级，按「正文是否完整落在可视区」决定这一拍收不收。
 */
object CommentRules {

    private val LIKE = Regex("^[0-9]+(\\.[0-9])?万?$")

    fun parse(
        flat: List<NodeRec>,
        children: Map<Int, List<Int>>,
        width: Int,
        viewportTop: Int,
        viewportBottom: Int,
        fallbackLevel1: String
    ): CommentScan {
        val total = flat.firstNotNullOfOrNull { Words.COMMENT_HEADER.find(it.text)?.groupValues?.get(1)?.toIntOrNull() }
        val level2Indent = (width * 0.24).toInt()

        fun descendants(root: Int): List<NodeRec> {
            val out = ArrayList<NodeRec>()
            val stack = ArrayDeque<Int>()
            stack.addLast(root)
            var guard = 0
            while (stack.isNotEmpty() && guard++ < 4000) {
                val current = stack.removeLast()
                flat.getOrNull(current)?.let(out::add)
                children[current]?.forEach(stack::addLast)
            }
            return out
        }

        fun ancestors(start: NodeRec): List<NodeRec> {
            val chain = ArrayList<NodeRec>()
            var cursor = flat.getOrNull(start.parent)
            var guard = 0
            while (cursor != null && guard++ < 12) {
                chain.add(cursor)
                cursor = flat.getOrNull(cursor.parent)
            }
            return chain
        }

        // 作者：可点击、文本像昵称、落在可视区、左缩进是两档之一。
        val authors = flat.filter { node ->
            node.clickable &&
                node.cls.endsWith("TextView") &&
                node.text.isNotEmpty() &&
                node.text.length <= 30 &&
                node.height in 30..140 &&
                node.top >= viewportTop - 2 && node.bottom <= viewportBottom + 2 &&
                !node.text.startsWith("展开") &&
                !node.text.startsWith("收起") &&
                !node.text.startsWith("说点什么") &&
                node.text !in Words.COMMENT_NOISE &&
                !node.text.contains("到底了") &&
                !Words.COMMENT_HEADER.containsMatchIn(node.text) &&
                !Words.COMMENT_META.matches(node.text)
        }

        val items = ArrayList<CommentItem>()
        val seenAuthorIndices = HashSet<Int>()

        for (author in authors) {
            if (!seenAuthorIndices.add(author.index)) continue
            val level = if (author.left >= level2Indent) 2 else 1
            // 向上找到同时包含「作者 + 元信息」的最小容器
            val container = ancestors(author).firstOrNull { ancestor ->
                descendants(ancestor.index).any { Words.COMMENT_META.matches(it.text) }
            } ?: continue
            val scoped = descendants(container.index)
                .filter { it.text.isNotEmpty() && it.index != author.index }
                .sortedWith(compareBy({ it.top }, { it.left }))
            val meta = scoped.firstOrNull { Words.COMMENT_META.matches(it.text) } ?: continue
            val like = scoped.firstOrNull {
                it.left >= (width * 0.72).toInt() && LIKE.matches(it.text)
            }
            val content = scoped.firstOrNull { node ->
                node.index != meta.index && node.index != like?.index &&
                    node.top >= author.top &&
                    Math.abs(node.left - author.left) <= 50 &&
                    !Words.COMMENT_META.matches(node.text) &&
                    !Words.COMMENT_HEADER.containsMatchIn(node.text) &&
                    node.text !in Words.COMMENT_NOISE &&
                    node.text != "作者" &&
                    node.text.isNotBlank()
            } ?: continue
            // 正文被屏顶/屏底裁掉时不收：等下一拍滚到完整可见再写，免得落一截断句。
            if (content.top < viewportTop - 2 || content.bottom > viewportBottom + 2) continue
            if (content.text.length < 1) continue
            items.add(
                CommentItem(
                    level = level,
                    author = author.text,
                    content = content.text,
                    meta = meta.text,
                    likeText = like?.text.orEmpty(),
                    parentKey = "",
                    top = author.top,
                    left = author.left
                )
            )
        }

        val ordered = items.sortedBy { it.top }
        val withParent = ArrayList<CommentItem>()
        var lastLevel1 = fallbackLevel1
        for (item in ordered) {
            if (item.level == 1) {
                lastLevel1 = item.key
                withParent.add(item.copy(parentKey = ""))
            } else {
                withParent.add(item.copy(parentKey = lastLevel1))
            }
        }

        // 「展开 N 条回复」：文本节点本身不可点，点它的整行父容器。
        val expandNodes = flat.filter {
            it.text.isNotEmpty() && Words.EXPAND_REPLY.containsMatchIn(it.text) &&
                it.top >= viewportTop - 2 && it.bottom <= viewportBottom + 2
        }
        val expands = expandNodes.mapNotNull { node ->
            val count = Words.EXPAND_REPLY.find(node.text)?.groupValues?.get(1)?.toIntOrNull() ?: return@mapNotNull null
            val target = (listOf(node) + ancestors(node)).firstOrNull { it.clickable && it.height >= 40 } ?: node
            val parent = withParent.filter { it.level == 1 && it.top < node.top }.maxByOrNull { it.top }
            ExpandButton(
                text = node.text,
                count = count,
                parentKey = parent?.key ?: fallbackLevel1,
                top = node.top,
                index = target.index
            )
        }.distinctBy { it.key }

        return CommentScan(total, withParent, expands, lastLevel1)
    }
}
