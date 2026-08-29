// SPDX-FileCopyrightText: 2026 lyty1997
// SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

package com.docrestore.platform

import java.net.URL

/** #54 冻结的业务 transport 约束；实际 call 由 #65/#58 实现。 */
internal object LanTransportPolicy {
  const val TRANSPORT_NAME = "android-network-https-url-connection"
  const val TLS_PROTOCOL = "TLSv1.3"
  const val AUTOMATIC_REDIRECTS = false
  const val AUTOMATIC_RETRIES = false

  fun requireHttps(url: URL) {
    require(url.protocol == "https") {
      "DocRestore LAN transport only accepts HTTPS"
    }
  }
}
