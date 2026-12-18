package com.ted.xhscrawler

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * 用真机采样到的评论页 bounds 复刻一棵最小树，锁住三条解析约定：
 * 一级/二级按左缩进分层、元信息行识别、正文被裁时不入库。
 */
class CommentRulesTest {

    private fun node(
        index: Int,
        parent: Int,
        cls: String,
        text: String = "",
        left: Int = 0,
        top: Int = 0,
        right: Int = 0,
        bottom: Int = 0,
        clickable: Boolean = false,
        scrollable: Boolean = false
    ) = NodeRec(index, parent, cls, "", text, "", left, top, right, bottom, clickable, scrollable)

    private fun tree(contentBottom: Int = 790): Pair<List<NodeRec>, Map<Int, List<Int>>> {
        val nodes = listOf(
            node(0, -1, "FrameLayout", left = 0, top = 0, right = 1080, bottom = 2460),
            node(1, 0, "RecyclerView", left = 0, top = 299, right = 1080, bottom = 2262, scrollable = true),
            node(2, 0, "TextView", "共 30 条评论", 24, 420, 300, 470),
            node(3, 1, "LinearLayout", left = 0, top = 636, right = 1080, bottom = 980, clickable = true),
            node(4, 3, "ImageView", left = 32, top = 650, right = 160, bottom = 778),
            node(5, 3, "TextView", "数到三就不哭", 192, 650, 470, 721, clickable = true),
            node(6, 3, "TextView", "作者", 755, 650, 863, 715),
            node(7, 3, "TextView", "这块 ESP32 板子真不错", 192, 730, 800, contentBottom),
            node(8, 3, "TextView", "05-28 湖南 回复", 192, contentBottom + 10, 400, contentBottom + 70),
            node(9, 3, "TextView", "123", 897, 730, 960, 780),
            node(10, 1, "LinearLayout", left = 0, top = 996, right = 1080, bottom = 1076, clickable = true),
            node(11, 10, "TextView", "展开 4 条回复", 259, 1009, 420, 1066),
            node(12, 1, "LinearLayout", left = 164, top = 1076, right = 1080, bottom = 1400, clickable = true),
            node(13, 12, "ImageView", left = 192, top = 1086, right = 274, bottom = 1166),
            node(14, 12, "TextView", "天亮之前", 288, 1086, 500, 1157, clickable = true),
            node(15, 12, "TextView", "同意", 288, 1166, 800, 1226),
            node(16, 12, "TextView", "05-28 江苏 回复", 288, 1236, 450, 1296),
            node(17, 12, "TextView", "2", 900, 1166, 960, 1216)
        )
        val children = HashMap<Int, MutableList<Int>>()
        nodes.filter { it.parent >= 0 }.forEach { child ->
            children.getOrPut(child.parent) { ArrayList() }.add(child.index)
        }
        return nodes to children
    }

    @Test
    fun `解析一级评论与二级回复并接上父子关系`() {
        val (nodes, children) = tree()
        val scan = CommentRules.parse(nodes, children, 1080, 299, 2262, "")

        assertEquals(30, scan.total)
        assertEquals(2, scan.items.size)

        val parent = scan.items[0]
        assertEquals(1, parent.level)
        assertEquals("数到三就不哭", parent.author)
        assertEquals("这块 ESP32 板子真不错", parent.content)
        assertEquals("05-28 湖南 回复", parent.meta)
        assertEquals("123", parent.likeText)
        assertTrue(parent.parentKey.isEmpty())

        val reply = scan.items[1]
        assertEquals(2, reply.level)
        assertEquals("天亮之前", reply.author)
        assertEquals("同意", reply.content)
        assertEquals(parent.key, reply.parentKey)

        assertEquals(1, scan.expands.size)
        assertEquals(4, scan.expands[0].count)
        assertEquals(parent.key, scan.expands[0].parentKey)
        assertEquals(10, scan.expands[0].index)
        assertEquals(parent.key, scan.lastLevel1Key)
    }

    @Test
    fun `正文被屏底裁掉时不入库，滚到完整可见再收`() {
        val (nodes, children) = tree(contentBottom = 2290)
        val scan = CommentRules.parse(nodes, children, 1080, 299, 2262, "")
        assertTrue(scan.items.none { it.content == "这块 ESP32 板子真不错" })
        assertNotNull(scan.items.firstOrNull { it.author == "天亮之前" })
    }

    @Test
    fun `没有一级评论在屏上时二级回复沿用上一屏的父键`() {
        val nodes = listOf(
            node(0, -1, "FrameLayout", left = 0, top = 0, right = 1080, bottom = 2460),
            node(1, 0, "RecyclerView", left = 0, top = 299, right = 1080, bottom = 2262, scrollable = true),
            node(2, 1, "LinearLayout", left = 164, top = 400, right = 1080, bottom = 740, clickable = true),
            node(3, 2, "ImageView", left = 192, top = 410, right = 274, bottom = 490),
            node(4, 2, "TextView", "天亮之前", 288, 410, 500, 481, clickable = true),
            node(5, 2, "TextView", "同意", 288, 490, 800, 550),
            node(6, 2, "TextView", "05-28 江苏 回复", 288, 560, 450, 620),
            node(7, 2, "TextView", "2", 900, 490, 960, 540)
        )
        val children = mapOf(0 to listOf(1), 1 to listOf(2), 2 to listOf(3, 4, 5, 6, 7))
        val scan = CommentRules.parse(nodes, children, 1080, 299, 2262, "1|旧评论|正文|05-28 湖南 回复")
        val reply = scan.items.firstOrNull { it.level == 2 }
        assertNotNull(reply)
        assertEquals("1|旧评论|正文|05-28 湖南 回复", reply!!.parentKey)
    }

    @Test
    fun `评论区头部占位和作者赞过不算评论`() {
        val nodes = listOf(
            node(0, -1, "FrameLayout", left = 0, top = 0, right = 1080, bottom = 2460),
            node(1, 0, "RecyclerView", left = 0, top = 299, right = 1080, bottom = 2262, scrollable = true),
            // 顶部搜索框/输入框占位：作者文本是「说点什么...」，正文位置是「共 N 条评论」。
            node(2, 1, "LinearLayout", left = 0, top = 400, right = 1080, bottom = 600, clickable = true),
            node(3, 2, "TextView", "说点什么...", 192, 440, 640, 510, clickable = true),
            node(4, 2, "TextView", "共 40 条评论", 24, 500, 300, 550),
            node(5, 2, "TextView", "10-30 上海 回复", 192, 560, 400, 620),
            // 正常评论里「作者赞过」是标记，真正的正文在下一行。
            node(6, 1, "LinearLayout", left = 0, top = 700, right = 1080, bottom = 980, clickable = true),
            node(7, 6, "TextView", "化缘道人", 192, 710, 400, 781, clickable = true),
            node(8, 6, "TextView", "作者赞过", 192, 790, 320, 840),
            node(9, 6, "TextView", "这个桌面机器人怎么做的", 192, 850, 800, 910),
            node(10, 6, "TextView", "10-30 安徽 回复", 192, 920, 400, 980)
        )
        val children = HashMap<Int, MutableList<Int>>()
        nodes.filter { it.parent >= 0 }.forEach { children.getOrPut(it.parent) { ArrayList() }.add(it.index) }

        val scan = CommentRules.parse(nodes, children, 1080, 299, 2262, "")

        assertTrue(scan.items.none { it.author.startsWith("说点什么") })
        assertTrue(scan.items.none { it.content.contains("条评论") })
        val item = scan.items.single { it.author == "化缘道人" }
        assertEquals("这个桌面机器人怎么做的", item.content)
    }
}
