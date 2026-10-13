package com.ted.xianyucrawler

import android.content.Context
import android.os.Environment
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * 结果落盘。写到应用外部目录，用户可直接通过 adb 取走，
 * 不依赖任何 root 或 SD 卡写权限。
 */
object Store {
    private const val DIR = "xianyu_crawler"

    private fun baseDir(ctx: Context): File =
        File(Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOCUMENTS), DIR)

    fun ordersFile(ctx: Context): File {
        val dir = baseDir(ctx)
        if (!dir.exists()) dir.mkdirs()
        val stamp = SimpleDateFormat("yyyyMMdd_HHmmss", Locale.US).format(Date())
        return File(dir, "xianyu_orders_$stamp.jsonl")
    }

    fun logFile(ctx: Context): File {
        val dir = baseDir(ctx)
        if (!dir.exists()) dir.mkdirs()
        val stamp = SimpleDateFormat("yyyyMMdd_HHmmss", Locale.US).format(Date())
        return File(dir, "crawler_$stamp.log")
    }

    fun append(file: File, line: String) {
        runCatching { file.appendText(line + "\n", Charsets.UTF_8) }
    }
}