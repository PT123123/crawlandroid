package com.ted.xianyucrawler

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ListParserTest {
    @Test
    fun recognizesCompositeRefundStatusPrefixes() {
        assertTrue(ListParser.isStatusText("退款成功，交易关闭"))
        assertTrue(ListParser.isStatusText("交易关闭，退款成功"))
    }

    @Test
    fun recognizesWaitForPaymentCopy() {
        assertTrue(ListParser.isStatusText("等待买家付款"))
    }

    @Test
    fun leavesProductTitlesOutsideTheStatusPrefixes() {
        assertFalse(ListParser.isStatusText("铠侠 RC20 固态硬盘"))
    }
}
