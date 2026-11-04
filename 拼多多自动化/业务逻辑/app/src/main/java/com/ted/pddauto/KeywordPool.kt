package com.ted.pddauto

import java.util.Locale

/**
 * 关键词队列：种子词 + 扩展词共用一条队列，深度受配置限制。
 *
 * 每次状态变化都往 keywords.jsonl 追加一行（只追加、不改写），
 * 电脑端按关键词取最后一条即为最新状态；设备端重启不承诺续跑。
 */
class KeywordPool(private val onEvent: (keyword: String, source: String, parent: String, depth: Int, status: String, note: String) -> Unit) {
    enum class Status(val wire: String) {
        PENDING("pending"), RUNNING("running"), DONE("done"),
        FAILED("failed"), SKIPPED("skipped"), DROPPED("dropped")
    }

    data class Entry(
        val keyword: String,
        val source: String,
        val parent: String,
        val depth: Int,
        var status: Status,
        var note: String = ""
    )

    private val entries = LinkedHashMap<String, Entry>()

    fun statusOf(keyword: String): Status? = entries[normalize(keyword)]?.status

    fun entryOf(keyword: String): Entry? = entries[normalize(keyword)]

    fun depthOf(keyword: String): Int? = entries[normalize(keyword)]?.depth

    /** @return 入队结果：new=新增，queued=关键词已存在但优先级更高，seen=已采或正在采，full=队列已达上限。 */
    @Synchronized
    fun add(keyword: String, source: String, parent: String, depth: Int, maxQueue: Int): String {
        val clean = keyword.trim().replace(Regex("\\s+"), " ")
        if (clean.length !in 2..40) return "seen"
        val key = normalize(clean)
        val existing = entries[key]
        if (existing != null) {
            // 被 /clear 丢掉的词，电脑端再点名一次就该重新排队；done/failed 的记忆不动。
            if (existing.status == Status.DROPPED) {
                entries[key] = Entry(clean, source, parent, depth, Status.PENDING)
                onEvent(clean, source, parent, depth, "pending", "重新入队")
                return "new"
            }
            if (existing.status == Status.PENDING && depth < existing.depth) {
                entries[key] = existing.copy(depth = depth, source = source, parent = parent)
                onEvent(clean, source, parent, depth, "pending", "更早深度")
                return "queued"
            }
            return "seen"
        }
        if (entries.size >= maxQueue) return "full"
        entries[key] = Entry(clean, source, parent, depth, Status.PENDING)
        onEvent(clean, source, parent, depth, "pending", "")
        return "new"
    }

    @Synchronized
    fun nextPending(excludeDepthOver: Int): Entry? =
        entries.values.firstOrNull { it.status == Status.PENDING && it.depth <= excludeDepthOver }

    @Synchronized
    fun mark(entry: Entry, status: Status, note: String = "") {
        entry.status = status
        entry.note = note
        onEvent(entry.keyword, entry.source, entry.parent, entry.depth, status.wire, note)
    }

    @Synchronized
    fun seedAll(raw: List<String>, source: String, parent: String, maxQueue: Int): Int {
        var added = 0
        raw.forEach { keyword -> if (add(keyword, source, parent, 0, maxQueue) == "new") added++ }
        return added
    }

    @Synchronized
    fun pendingCount(): Int = entries.values.count { it.status == Status.PENDING }

    /** 同一个父词已经挂了多少子词，用来限制 expansionMaxPerSource。 */
    @Synchronized
    fun childCount(parent: String): Int {
        val wanted = normalize(parent)
        return entries.values.count { normalize(it.parent) == wanted }
    }

    @Synchronized
    fun doneCount(): Int = entries.values.count { it.status == Status.DONE }

    @Synchronized
    fun snapshotJson(): String = entries.values.take(80).joinToString(prefix = "[", postfix = "]") { e ->
        Json.line(
            listOf(
                "keyword" to Json.str(e.keyword),
                "source" to Json.str(e.source),
                "parent" to Json.str(e.parent),
                "depth" to Json.num(e.depth),
                "status" to Json.str(e.status.wire),
                "note" to Json.str(e.note)
            )
        )
    }

    @Synchronized
    fun clearPending(): Int {
        val pending = entries.values.filter { it.status == Status.PENDING }
        pending.forEach { mark(it, Status.DROPPED, "电脑端清空") }
        return pending.size
    }

    /** fresh=1 重跑同一批词时用：只把「已采完」的记忆放回待采，不碰手动清掉和失败的。 */
    @Synchronized
    fun resetDone(): Int {
        val done = entries.values.filter { it.status == Status.DONE }
        done.forEach { mark(it, Status.PENDING, "重跑") }
        return done.size
    }

    private fun normalize(keyword: String): String = keyword.trim().replace(Regex("\\s+"), " ").lowercase(Locale.ROOT)
}
