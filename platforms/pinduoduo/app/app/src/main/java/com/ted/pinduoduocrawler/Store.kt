package com.ted.pinduoduocrawler

import android.content.Context
import android.os.Environment
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

object Store {
    private const val DIR = "pinduoduo_crawler"
    private fun base(ctx: Context): File =
        File(ctx.getExternalFilesDir(Environment.DIRECTORY_DOCUMENTS) ?: ctx.filesDir, DIR)
    private fun stamped(ctx: Context, prefix: String, extension: String): File {
        val dir = base(ctx)
        if (!dir.exists()) dir.mkdirs()
        val stamp = SimpleDateFormat("yyyyMMdd_HHmmss", Locale.US).format(Date())
        return File(dir, "${prefix}_$stamp.$extension")
    }
    fun ordersFile(ctx: Context): File = stamped(ctx, "pinduoduo_orders", "jsonl")
    fun logFile(ctx: Context): File = stamped(ctx, "crawler", "log")
    fun failuresFile(ctx: Context): File = stamped(ctx, "pinduoduo_failures", "jsonl")
    fun repairTargetsFile(ctx: Context): File = File(base(ctx), "repair_targets.jsonl")
    fun knownOrderNosFile(ctx: Context): File = File(base(ctx), "known_order_nos.txt")
    fun append(file: File, line: String) { runCatching { file.appendText(line + "\n", Charsets.UTF_8) } }
}
