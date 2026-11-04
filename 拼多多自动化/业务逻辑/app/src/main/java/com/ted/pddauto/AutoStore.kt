package com.ted.pddauto

import android.content.Context
import android.os.Environment
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit

/**
 * 设备暂存目录与「非阻塞」落盘。
 *
 * 采集节拍在主线程上跑，任何一次 appendText 都可能因为 IO 抖动卡住下一轮，
 * 所以所有写入都丢进单线程队列；控制端只置位、不等待磁盘。
 * 停止或退出时才 flush，最多等 5 秒，超了就记一条积压告警。
 */
object AutoStore {
    private const val DIR = "pdd_auto"

    @Volatile private var baseDir: File? = null
    private val queue = LinkedBlockingQueue<() -> Unit>()
    private val worker = Thread({
        while (true) {
            val task = try {
                queue.take()
            } catch (e: InterruptedException) {
                return@Thread
            }
            if (task === SHUTDOWN) return@Thread
            runCatching { task.invoke() }.onFailure { failures++ }
        }
    }, "pdd-auto-writer").apply { isDaemon = true }

    private val SHUTDOWN: () -> Unit = {}

    @Volatile private var started = false
    @Volatile private var failures = 0

    fun base(ctx: Context): File {
        baseDir?.let { return it }
        val dir = File(
            ctx.getExternalFilesDir(Environment.DIRECTORY_DOCUMENTS) ?: ctx.filesDir, DIR
        ).apply { if (!exists()) mkdirs() }
        baseDir = dir
        return dir
    }

    fun ensureWorker() {
        if (started) return
        synchronized(this) {
            if (!started) {
                worker.start()
                started = true
            }
        }
    }

    fun append(file: File, line: String) {
        ensureWorker()
        queue.offer({ file.appendText(line + "\n", Charsets.UTF_8) })
        AutoState.writeQueueBacklog = queue.size
    }

    fun appendText(file: File, text: String) {
        ensureWorker()
        queue.offer({ file.writeText(text, Charsets.UTF_8) })
    }

    fun flush(timeoutMs: Long = 5_000): Boolean {
        val done = java.util.concurrent.CountDownLatch(1)
        ensureWorker()
        queue.offer({ done.countDown() })
        val flushed = done.await(timeoutMs, TimeUnit.MILLISECONDS)
        AutoState.writeQueueBacklog = queue.size
        return flushed
    }

    fun stats(): String = "写队列积压 ${queue.size} 行，失败 $failures 次"

    fun shutdown() {
        queue.offer(SHUTDOWN)
    }

    // ---- 具体文件 ----
    fun screensFile(ctx: Context, session: String): File = File(base(ctx), "screens_$session.jsonl")
    fun eventsFile(ctx: Context, session: String): File = File(base(ctx), "events_$session.jsonl")
    fun keywordsFile(ctx: Context): File = File(base(ctx), "keywords.jsonl")
    fun stateFile(ctx: Context): File = File(base(ctx), "state.json")
    fun logFile(ctx: Context): File = File(base(ctx), "crawler.log")
    fun configFile(ctx: Context): File = File(base(ctx), "config.json")
    fun seedsFile(ctx: Context): File = File(base(ctx), "seeds.txt")
    fun targetsFile(ctx: Context): File = File(base(ctx), "targets.txt")

    fun stamp(): String = SimpleDateFormat("yyyyMMdd_HHmmss", Locale.US).format(Date())
    fun clock(): String = SimpleDateFormat("yyyy-MM-dd HH:mm:ss", Locale.US).format(Date())
}
