// SPDX-FileCopyrightText: 2026 lyty1997
// SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

package com.docrestore.platform

import android.Manifest
import android.app.NotificationManager
import android.content.ComponentName
import android.content.ContentValues
import android.content.Context
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Color
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import android.net.nsd.NsdManager
import android.net.nsd.NsdServiceInfo
import android.os.Build
import android.os.Environment
import android.provider.MediaStore
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import androidx.camera.core.CameraSelector
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.core.graphics.createBitmap
import androidx.core.graphics.get
import androidx.work.ExistingWorkPolicy
import androidx.work.OneTimeWorkRequest
import androidx.work.WorkManager
import com.google.zxing.BarcodeFormat
import com.google.zxing.BinaryBitmap
import com.google.zxing.RGBLuminanceSource
import com.google.zxing.common.HybridBinarizer
import com.google.zxing.qrcode.QRCodeReader
import com.google.zxing.qrcode.QRCodeWriter
import java.io.File
import java.io.FileOutputStream
import java.math.BigInteger
import java.net.InetAddress
import java.net.Socket
import java.security.KeyPairGenerator
import java.security.KeyStore
import java.security.MessageDigest
import java.security.Principal
import java.security.PrivateKey
import java.security.SecureRandom
import java.security.Signature
import java.security.cert.X509Certificate
import java.security.spec.ECGenParameterSpec
import java.util.Date
import java.util.UUID
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.Future
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicReference
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec
import javax.net.ssl.KeyManager
import javax.net.ssl.KeyManagerFactory
import javax.net.ssl.SSLContext
import javax.net.ssl.SSLEngine
import javax.net.ssl.SSLServerSocket
import javax.net.ssl.SSLSocket
import javax.net.ssl.TrustManager
import javax.net.ssl.TrustManagerFactory
import javax.net.ssl.X509ExtendedKeyManager
import javax.net.ssl.X509KeyManager
import javax.net.ssl.X509TrustManager
import javax.security.auth.x500.X500Principal

internal class PlatformProbeRunner(
  private val context: Context,
) {
  fun run(capability: PlatformCapability): ProbeResult = try {
    when (capability) {
      PlatformCapability.CAMERA -> probeCamera()
      PlatformCapability.MEDIA_STORE -> probeMediaStore()
      PlatformCapability.NO_BACKUP_STORAGE -> probeNoBackupStorage()
      PlatformCapability.KEYSTORE_AES -> probeKeystoreAes()
      PlatformCapability.KEYSTORE_DEVICE_KEY -> probeKeystoreDeviceKey()
      PlatformCapability.NSD -> probeNsd()
      PlatformCapability.QR_DECODE -> probeQrDecode()
      PlatformCapability.TLS13_MTLS -> probeTls13Mtls()
      PlatformCapability.WIFI_NETWORK -> probeWifiNetwork()
      PlatformCapability.NOTIFICATIONS -> probeNotifications()
      PlatformCapability.WORK_MANAGER -> probeWorkManager()
      PlatformCapability.FOREGROUND_SERVICE -> probeForegroundService()
    }
  } catch (_: SecurityException) {
    result(
      capability,
      ProbeStatus.NEEDS_PERMISSION,
      ProbeCode.PERMISSION_REQUIRED,
    )
  } catch (_: Exception) {
    result(capability, ProbeStatus.FAILED, ProbeCode.INTERNAL_ERROR)
  }

  private fun result(
    capability: PlatformCapability,
    status: ProbeStatus,
    code: ProbeCode,
    cleanup: ProbeCleanup = ProbeCleanup.NOT_APPLICABLE,
  ): ProbeResult = ProbeResult.create(
    context = context,
    capability = capability,
    status = status,
    code = code,
    cleanup = cleanup,
  )

  private fun probeCamera(): ProbeResult {
    val capability = PlatformCapability.CAMERA
    if (!context.packageManager.hasSystemFeature(PackageManager.FEATURE_CAMERA_ANY)) {
      return result(capability, ProbeStatus.UNSUPPORTED, ProbeCode.FEATURE_ABSENT)
    }
    if (context.checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED) {
      return result(
        capability,
        ProbeStatus.NEEDS_PERMISSION,
        ProbeCode.PERMISSION_REQUIRED,
      )
    }

    val providerFuture = ProcessCameraProvider.getInstance(context)
    val provider = try {
      providerFuture.get(CAMERA_TIMEOUT_SECONDS, TimeUnit.SECONDS)
    } catch (failure: Exception) {
      if (failure.isProbeDeadlineExceeded()) {
        return result(capability, ProbeStatus.FAILED, ProbeCode.TIMEOUT)
      }
      throw failure
    }
    return if (provider.hasCamera(CameraSelector.DEFAULT_BACK_CAMERA)) {
      result(capability, ProbeStatus.SUPPORTED, ProbeCode.OK)
    } else {
      result(capability, ProbeStatus.UNSUPPORTED, ProbeCode.FEATURE_ABSENT)
    }
  }

  private fun probeMediaStore(): ProbeResult {
    val capability = PlatformCapability.MEDIA_STORE
    val resolver = context.contentResolver
    val values = ContentValues().apply {
      put(
        MediaStore.Images.Media.DISPLAY_NAME,
        "docrestore-platform-probe-${UUID.randomUUID()}.png",
      )
      put(MediaStore.Images.Media.MIME_TYPE, "image/png")
      put(
        MediaStore.Images.Media.RELATIVE_PATH,
        "${Environment.DIRECTORY_PICTURES}/DocRestore/Probe",
      )
      put(MediaStore.Images.Media.IS_PENDING, 1)
    }

    val uri = resolver.insert(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, values)
      ?: return result(capability, ProbeStatus.FAILED, ProbeCode.OPERATION_REJECTED)

    val bodyResult = try {
      resolver.openOutputStream(uri, "w")?.use { output ->
        val bitmap = createBitmap(1, 1)
        try {
          bitmap.eraseColor(Color.WHITE)
          check(bitmap.compress(Bitmap.CompressFormat.PNG, 100, output))
        } finally {
          bitmap.recycle()
        }
      } ?: error("MediaStore output stream is unavailable")

      values.clear()
      values.put(MediaStore.Images.Media.IS_PENDING, 0)
      check(resolver.update(uri, values, null, null) == 1)
      resolver.query(
        uri,
        arrayOf(MediaStore.Images.Media.SIZE),
        null,
        null,
        null,
      )?.use { cursor ->
        check(cursor.moveToFirst())
        check(cursor.getLong(0) > 0L)
      } ?: error("MediaStore probe row is unavailable")

      val readback = resolver.openInputStream(uri)?.use { input ->
        input.readBytes()
      } ?: error("MediaStore input stream is unavailable")
      check(validateMediaStoreProbePng(readback, ::decodeMediaStoreProbePng))

      result(
        capability,
        ProbeStatus.SUPPORTED,
        ProbeCode.OK,
        ProbeCleanup.COMPLETE,
      )
    } catch (_: SecurityException) {
      result(
        capability,
        ProbeStatus.NEEDS_PERMISSION,
        ProbeCode.PERMISSION_REQUIRED,
        ProbeCleanup.COMPLETE,
      )
    } catch (_: Exception) {
      result(
        capability,
        ProbeStatus.FAILED,
        ProbeCode.OPERATION_REJECTED,
        ProbeCleanup.COMPLETE,
      )
    }

    val cleanupComplete = try {
      resolver.delete(uri, null, null) == 1
    } catch (_: Exception) {
      false
    }
    return if (cleanupComplete) {
      bodyResult
    } else {
      result(
        capability,
        ProbeStatus.FAILED,
        ProbeCode.CLEANUP_FAILED,
        ProbeCleanup.FAILED,
      )
    }
  }

  private fun decodeMediaStoreProbePng(payload: ByteArray): DecodedProbeImage? {
    val bitmap = BitmapFactory.decodeByteArray(payload, 0, payload.size) ?: return null
    return try {
      DecodedProbeImage(
        width = bitmap.width,
        height = bitmap.height,
        argb = bitmap[0, 0],
      )
    } finally {
      bitmap.recycle()
    }
  }

  private fun probeNoBackupStorage(): ProbeResult {
    val capability = PlatformCapability.NO_BACKUP_STORAGE
    val probeFile = File(
      context.noBackupFilesDir,
      "platform-probe-${UUID.randomUUID()}.bin",
    )
    val payload = ByteArray(32).also(SecureRandom()::nextBytes)
    val bodyResult = try {
      FileOutputStream(probeFile).use { output ->
        output.write(payload)
        output.fd.sync()
      }
      check(MessageDigest.isEqual(payload, probeFile.readBytes()))
      result(
        capability,
        ProbeStatus.SUPPORTED,
        ProbeCode.OK,
        ProbeCleanup.COMPLETE,
      )
    } catch (_: Exception) {
      result(
        capability,
        ProbeStatus.FAILED,
        ProbeCode.OPERATION_REJECTED,
        ProbeCleanup.COMPLETE,
      )
    }

    return if (!probeFile.exists() || probeFile.delete()) {
      bodyResult
    } else {
      result(
        capability,
        ProbeStatus.FAILED,
        ProbeCode.CLEANUP_FAILED,
        ProbeCleanup.FAILED,
      )
    }
  }

  private fun probeKeystoreAes(): ProbeResult {
    val capability = PlatformCapability.KEYSTORE_AES
    val alias = "docrestore_probe_aes_${UUID.randomUUID()}"
    val bodyResult = try {
      val generator = KeyGenerator.getInstance(
        KeyProperties.KEY_ALGORITHM_AES,
        ANDROID_KEYSTORE,
      )
      generator.init(
        KeyGenParameterSpec.Builder(
          alias,
          KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT,
        )
          .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
          .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
          .setRandomizedEncryptionRequired(true)
          .build(),
      )
      generator.generateKey()

      val secretKey = androidKeyStore().getKey(alias, null) as SecretKey
      check(secretKey.encoded == null)
      val plaintext = ByteArray(32).also(SecureRandom()::nextBytes)
      val encrypt = Cipher.getInstance(AES_GCM_TRANSFORMATION)
      encrypt.init(Cipher.ENCRYPT_MODE, secretKey)
      val ciphertext = encrypt.doFinal(plaintext)
      val decrypt = Cipher.getInstance(AES_GCM_TRANSFORMATION)
      decrypt.init(
        Cipher.DECRYPT_MODE,
        secretKey,
        GCMParameterSpec(GCM_TAG_BITS, encrypt.iv),
      )
      check(MessageDigest.isEqual(plaintext, decrypt.doFinal(ciphertext)))
      result(
        capability,
        ProbeStatus.SUPPORTED,
        ProbeCode.OK,
        ProbeCleanup.COMPLETE,
      )
    } catch (_: Exception) {
      result(
        capability,
        ProbeStatus.FAILED,
        ProbeCode.OPERATION_REJECTED,
        ProbeCleanup.COMPLETE,
      )
    }

    return withAliasCleanup(capability, bodyResult, listOf(alias))
  }

  private fun probeKeystoreDeviceKey(): ProbeResult {
    val capability = PlatformCapability.KEYSTORE_DEVICE_KEY
    val alias = "docrestore_probe_device_${UUID.randomUUID()}"
    val bodyResult = try {
      createEcKey(alias)
      val keyStore = androidKeyStore()
      val privateKey = keyStore.getKey(alias, null) as PrivateKey
      check(privateKey.encoded == null)
      val certificate = keyStore.getCertificate(alias)
      val payload = ByteArray(32).also(SecureRandom()::nextBytes)
      val signer = Signature.getInstance("SHA256withECDSA")
      signer.initSign(privateKey)
      signer.update(payload)
      val signature = signer.sign()
      val verifier = Signature.getInstance("SHA256withECDSA")
      verifier.initVerify(certificate.publicKey)
      verifier.update(payload)
      check(verifier.verify(signature))
      result(
        capability,
        ProbeStatus.SUPPORTED,
        ProbeCode.OK,
        ProbeCleanup.COMPLETE,
      )
    } catch (_: Exception) {
      result(
        capability,
        ProbeStatus.FAILED,
        ProbeCode.OPERATION_REJECTED,
        ProbeCleanup.COMPLETE,
      )
    }

    return withAliasCleanup(capability, bodyResult, listOf(alias))
  }

  @Suppress("DEPRECATION")
  private fun probeNsd(): ProbeResult {
    val capability = PlatformCapability.NSD
    val manager = context.getSystemService(NsdManager::class.java)
      ?: return result(capability, ProbeStatus.UNSUPPORTED, ProbeCode.API_UNAVAILABLE)
    val started = AtomicBoolean(false)
    val startLatch = CountDownLatch(1)
    val stopLatch = CountDownLatch(1)
    val startFailure = AtomicReference<ProbeCode?>(null)
    val stopFailure = AtomicBoolean(false)
    var discoveryRequested = false
    var startTimedOut = false
    val listener = object : NsdManager.DiscoveryListener {
      override fun onDiscoveryStarted(serviceType: String) {
        started.set(true)
        startLatch.countDown()
      }

      override fun onStartDiscoveryFailed(serviceType: String, errorCode: Int) {
        startFailure.set(ProbeCode.OPERATION_REJECTED)
        startLatch.countDown()
      }

      override fun onDiscoveryStopped(serviceType: String) {
        stopLatch.countDown()
      }

      override fun onStopDiscoveryFailed(serviceType: String, errorCode: Int) {
        stopFailure.set(true)
        stopLatch.countDown()
      }

      override fun onServiceFound(serviceInfo: NsdServiceInfo) = Unit

      override fun onServiceLost(serviceInfo: NsdServiceInfo) = Unit
    }

    val bodyResult = try {
      manager.discoverServices(
        DOCRESTORE_SERVICE_TYPE,
        NsdManager.PROTOCOL_DNS_SD,
        listener,
      )
      discoveryRequested = true
      if (!startLatch.await(NSD_TIMEOUT_SECONDS, TimeUnit.SECONDS)) {
        startTimedOut = true
        result(capability, ProbeStatus.FAILED, ProbeCode.TIMEOUT)
      } else if (startFailure.get() != null) {
        result(capability, ProbeStatus.FAILED, startFailure.get()!!)
      } else {
        result(
          capability,
          ProbeStatus.SUPPORTED,
          ProbeCode.OK,
          ProbeCleanup.COMPLETE,
        )
      }
    } catch (_: SecurityException) {
      result(
        capability,
        ProbeStatus.NEEDS_PERMISSION,
        ProbeCode.PERMISSION_REQUIRED,
        ProbeCleanup.COMPLETE,
      )
    } catch (_: Exception) {
      result(
        capability,
        ProbeStatus.FAILED,
        ProbeCode.OPERATION_REJECTED,
        ProbeCleanup.COMPLETE,
      )
    }

    if (started.get() || (discoveryRequested && startTimedOut)) {
      try {
        manager.stopServiceDiscovery(listener)
        if (!stopLatch.await(NSD_TIMEOUT_SECONDS, TimeUnit.SECONDS)) {
          stopFailure.set(true)
        }
      } catch (_: Exception) {
        stopFailure.set(true)
      }
    }
    return if (stopFailure.get()) {
      result(
        capability,
        ProbeStatus.FAILED,
        ProbeCode.CLEANUP_FAILED,
        ProbeCleanup.FAILED,
      )
    } else {
      bodyResult
    }
  }

  private fun probeQrDecode(): ProbeResult {
    val capability = PlatformCapability.QR_DECODE
    val payload = "docrestore://platform-probe/v1"
    val matrix = QRCodeWriter().encode(
      payload,
      BarcodeFormat.QR_CODE,
      QR_DIMENSION,
      QR_DIMENSION,
    )
    val pixels = IntArray(QR_DIMENSION * QR_DIMENSION)
    for (y in 0 until QR_DIMENSION) {
      for (x in 0 until QR_DIMENSION) {
        pixels[(y * QR_DIMENSION) + x] = if (matrix[x, y]) {
          Color.BLACK
        } else {
          Color.WHITE
        }
      }
    }
    val source = RGBLuminanceSource(QR_DIMENSION, QR_DIMENSION, pixels)
    val decoded = QRCodeReader().decode(BinaryBitmap(HybridBinarizer(source))).text
    return if (decoded == payload) {
      result(capability, ProbeStatus.SUPPORTED, ProbeCode.OK)
    } else {
      result(capability, ProbeStatus.FAILED, ProbeCode.OPERATION_REJECTED)
    }
  }

  private fun probeTls13Mtls(): ProbeResult {
    val capability = PlatformCapability.TLS13_MTLS
    val serverAlias = "docrestore_probe_server_${UUID.randomUUID()}"
    val clientAlias = "docrestore_probe_client_${UUID.randomUUID()}"
    val aliases = listOf(serverAlias, clientAlias)
    val bodyResult = try {
      createEcKey(serverAlias)
      createEcKey(clientAlias)
      val keyStore = androidKeyStore()
      val serverCertificate = keyStore.getCertificate(serverAlias) as X509Certificate
      val clientCertificate = keyStore.getCertificate(clientAlias) as X509Certificate
      val delegate = keyManager(keyStore)

      val serverContext = SSLContext.getInstance(LanTransportPolicy.TLS_PROTOCOL)
      serverContext.init(
        arrayOf<KeyManager>(SingleAliasKeyManager(delegate, serverAlias)),
        arrayOf<TrustManager>(trustManager(clientCertificate)),
        SecureRandom(),
      )
      val clientContext = SSLContext.getInstance(LanTransportPolicy.TLS_PROTOCOL)
      clientContext.init(
        arrayOf<KeyManager>(SingleAliasKeyManager(delegate, clientAlias)),
        arrayOf<TrustManager>(trustManager(serverCertificate)),
        SecureRandom(),
      )

      val loopbackResult = runLoopbackMtls(serverContext, clientContext)
      when {
        !loopbackResult.cleanupComplete -> result(
          capability,
          ProbeStatus.FAILED,
          ProbeCode.CLEANUP_FAILED,
          ProbeCleanup.FAILED,
        )
        loopbackResult.outcome == LoopbackMtlsOutcome.SUCCEEDED -> result(
          capability,
          ProbeStatus.SUPPORTED,
          ProbeCode.OK,
          ProbeCleanup.COMPLETE,
        )
        loopbackResult.outcome == LoopbackMtlsOutcome.TIMED_OUT -> result(
          capability,
          ProbeStatus.FAILED,
          ProbeCode.TIMEOUT,
          ProbeCleanup.COMPLETE,
        )
        else -> result(
          capability,
          ProbeStatus.FAILED,
          ProbeCode.OPERATION_REJECTED,
          ProbeCleanup.COMPLETE,
        )
      }
    } catch (failure: Exception) {
      result(
        capability,
        ProbeStatus.FAILED,
        classifyProbeBodyFailure(failure, ProbeCode.OPERATION_REJECTED),
        ProbeCleanup.COMPLETE,
      )
    }

    return withAliasCleanup(capability, bodyResult, aliases)
  }

  private fun probeWifiNetwork(): ProbeResult {
    val capability = PlatformCapability.WIFI_NETWORK
    val manager = context.getSystemService(ConnectivityManager::class.java)
      ?: return result(capability, ProbeStatus.UNSUPPORTED, ProbeCode.API_UNAVAILABLE)
    val network = AtomicReference<Network?>(null)
    val available = CountDownLatch(1)
    val callback = object : ConnectivityManager.NetworkCallback() {
      override fun onAvailable(candidate: Network) {
        if (network.compareAndSet(null, candidate)) {
          available.countDown()
        }
      }
    }
    val request = NetworkRequest.Builder()
      .addTransportType(NetworkCapabilities.TRANSPORT_WIFI)
      .build()
    var registered = false
    val bodyResult = try {
      manager.registerNetworkCallback(request, callback)
      registered = true
      if (!available.await(WIFI_TIMEOUT_SECONDS, TimeUnit.SECONDS)) {
        result(
          capability,
          ProbeStatus.BLOCKED,
          ProbeCode.NO_WIFI_NETWORK,
          ProbeCleanup.COMPLETE,
        )
      } else {
        requireNotNull(network.get()).socketFactory.createSocket().use { socket ->
          check(!socket.isConnected)
        }
        result(
          capability,
          ProbeStatus.SUPPORTED,
          ProbeCode.OK,
          ProbeCleanup.COMPLETE,
        )
      }
    } catch (_: SecurityException) {
      result(
        capability,
        ProbeStatus.NEEDS_PERMISSION,
        ProbeCode.PERMISSION_REQUIRED,
        ProbeCleanup.COMPLETE,
      )
    } catch (_: Exception) {
      result(
        capability,
        ProbeStatus.FAILED,
        ProbeCode.OPERATION_REJECTED,
        ProbeCleanup.COMPLETE,
      )
    }

    val cleanupComplete = try {
      if (registered) {
        manager.unregisterNetworkCallback(callback)
      }
      true
    } catch (_: Exception) {
      false
    }
    return if (cleanupComplete) {
      bodyResult
    } else {
      result(
        capability,
        ProbeStatus.FAILED,
        ProbeCode.CLEANUP_FAILED,
        ProbeCleanup.FAILED,
      )
    }
  }

  private fun probeNotifications(): ProbeResult {
    val capability = PlatformCapability.NOTIFICATIONS
    if (
      Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
      context.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) !=
      PackageManager.PERMISSION_GRANTED
    ) {
      return result(
        capability,
        ProbeStatus.NEEDS_PERMISSION,
        ProbeCode.PERMISSION_REQUIRED,
      )
    }
    val manager = context.getSystemService(NotificationManager::class.java)
      ?: return result(capability, ProbeStatus.UNSUPPORTED, ProbeCode.API_UNAVAILABLE)
    return if (manager.areNotificationsEnabled()) {
      result(capability, ProbeStatus.SUPPORTED, ProbeCode.OK)
    } else {
      result(capability, ProbeStatus.BLOCKED, ProbeCode.OPERATION_REJECTED)
    }
  }

  private fun probeWorkManager(): ProbeResult {
    val capability = PlatformCapability.WORK_MANAGER
    val workName = "docrestore-platform-probe-${UUID.randomUUID()}"
    val manager = WorkManager.getInstance(context)
    val request = OneTimeWorkRequest.Builder(ProbeWorker::class.java).build()
    val outcome = runWorkManagerProbeLifecycle(
      workName = workName,
      timeoutSeconds = WORK_TIMEOUT_SECONDS,
      enqueue = { uniqueName ->
        manager.enqueueUniqueWork(
          uniqueName,
          ExistingWorkPolicy.REPLACE,
          request,
        ).result
      },
      cancel = { uniqueName ->
        manager.cancelUniqueWork(uniqueName).result
      },
    )

    if (outcome.cleanup == WorkManagerCleanupOutcome.FAILED) {
      return result(
        capability,
        ProbeStatus.FAILED,
        ProbeCode.CLEANUP_FAILED,
        ProbeCleanup.FAILED,
      )
    }
    val cleanup = when (outcome.cleanup) {
      WorkManagerCleanupOutcome.NOT_APPLICABLE -> ProbeCleanup.NOT_APPLICABLE
      WorkManagerCleanupOutcome.COMPLETE -> ProbeCleanup.COMPLETE
      WorkManagerCleanupOutcome.FAILED -> error("cleanup failure handled above")
    }
    return when (outcome.enqueue) {
      WorkManagerEnqueueOutcome.CONFIRMED -> result(
        capability,
        ProbeStatus.SUPPORTED,
        ProbeCode.OK,
        cleanup,
      )
      WorkManagerEnqueueOutcome.TIMED_OUT -> result(
        capability,
        ProbeStatus.FAILED,
        ProbeCode.TIMEOUT,
        cleanup,
      )
      WorkManagerEnqueueOutcome.REJECTED -> result(
        capability,
        ProbeStatus.FAILED,
        ProbeCode.OPERATION_REJECTED,
        cleanup,
      )
    }
  }

  private fun probeForegroundService(): ProbeResult {
    val capability = PlatformCapability.FOREGROUND_SERVICE
    val packageManager = context.packageManager
    val packageName = context.packageName
    val requestedPermissions = findRequestedPermissions(packageManager, packageName)
    val hasForegroundServicePermission =
      Manifest.permission.FOREGROUND_SERVICE in requestedPermissions
    val hasDataSyncPermission =
      FOREGROUND_SERVICE_DATA_SYNC_PERMISSION in requestedPermissions
    val serviceInfo = findSystemForegroundService(packageManager, packageName)
    val prerequisites = ForegroundServicePrerequisites(
      hasForegroundServicePermission = hasForegroundServicePermission,
      hasDataSyncPermission = hasDataSyncPermission,
      servicePresent = serviceInfo != null,
      serviceEnabled = serviceInfo?.enabled == true,
      hasDataSyncServiceType = serviceInfo != null &&
        (serviceInfo.foregroundServiceType and
          ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC) != 0,
    )
    if (!prerequisites.areReady()) {
      return result(
        capability,
        ProbeStatus.FAILED,
        ProbeCode.DEPENDENCY_NOT_READY,
      )
    }
    if (
      Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
      context.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) !=
      PackageManager.PERMISSION_GRANTED
    ) {
      return result(
        capability,
        ProbeStatus.NEEDS_PERMISSION,
        ProbeCode.PERMISSION_REQUIRED,
      )
    }
    val notificationManager = context.getSystemService(NotificationManager::class.java)
      ?: return result(
        capability,
        ProbeStatus.FAILED,
        ProbeCode.DEPENDENCY_NOT_READY,
      )
    if (!notificationManager.areNotificationsEnabled()) {
      return result(
        capability,
        ProbeStatus.BLOCKED,
        ProbeCode.OPERATION_REJECTED,
      )
    }
    return result(
      capability,
      ProbeStatus.MANUAL_REQUIRED,
      ProbeCode.MANUAL_TRANSITION_REQUIRED,
    )
  }

  @Suppress("DEPRECATION")
  private fun findRequestedPermissions(
    packageManager: PackageManager,
    packageName: String,
  ): Set<String> = try {
    val packageInfo = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
      packageManager.getPackageInfo(
        packageName,
        PackageManager.PackageInfoFlags.of(PackageManager.GET_PERMISSIONS.toLong()),
      )
    } else {
      packageManager.getPackageInfo(packageName, PackageManager.GET_PERMISSIONS)
    }
    packageInfo.requestedPermissions?.toSet().orEmpty()
  } catch (_: PackageManager.NameNotFoundException) {
    emptySet()
  }

  @Suppress("DEPRECATION")
  private fun findSystemForegroundService(
    packageManager: PackageManager,
    packageName: String,
  ): ServiceInfo? {
    val component = ComponentName(packageName, SYSTEM_FOREGROUND_SERVICE_CLASS_NAME)
    return try {
      if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
        packageManager.getServiceInfo(
          component,
          PackageManager.ComponentInfoFlags.of(
            PackageManager.MATCH_DISABLED_COMPONENTS.toLong(),
          ),
        )
      } else {
        packageManager.getServiceInfo(
          component,
          PackageManager.MATCH_DISABLED_COMPONENTS,
        )
      }
    } catch (_: PackageManager.NameNotFoundException) {
      null
    }
  }

  private fun androidKeyStore(): KeyStore = KeyStore.getInstance(ANDROID_KEYSTORE).apply {
    load(null)
  }

  private fun createEcKey(alias: String) {
    val now = System.currentTimeMillis()
    val generator = KeyPairGenerator.getInstance(
      KeyProperties.KEY_ALGORITHM_EC,
      ANDROID_KEYSTORE,
    )
    generator.initialize(
      KeyGenParameterSpec.Builder(
        alias,
        KeyProperties.PURPOSE_SIGN or KeyProperties.PURPOSE_VERIFY,
      )
        .setAlgorithmParameterSpec(ECGenParameterSpec("secp256r1"))
        .setDigests(KeyProperties.DIGEST_SHA256)
        .setCertificateSubject(X500Principal("CN=DocRestore Platform Probe"))
        .setCertificateSerialNumber(BigInteger.ONE)
        .setCertificateNotBefore(Date(now - CERTIFICATE_CLOCK_SKEW_MILLIS))
        .setCertificateNotAfter(Date(now + CERTIFICATE_VALIDITY_MILLIS))
        .build(),
    )
    generator.generateKeyPair()
  }

  private fun withAliasCleanup(
    capability: PlatformCapability,
    bodyResult: ProbeResult,
    aliases: List<String>,
  ): ProbeResult = if (deleteAliases(aliases)) {
    bodyResult
  } else {
    result(
      capability,
      ProbeStatus.FAILED,
      ProbeCode.CLEANUP_FAILED,
      ProbeCleanup.FAILED,
    )
  }

  private fun deleteAliases(aliases: List<String>): Boolean = try {
    val keyStore = androidKeyStore()
    aliases.forEach { alias ->
      if (keyStore.containsAlias(alias)) {
        keyStore.deleteEntry(alias)
      }
    }
    aliases.none(keyStore::containsAlias)
  } catch (_: Exception) {
    false
  }

  private fun keyManager(keyStore: KeyStore): X509KeyManager {
    val factory = KeyManagerFactory.getInstance(KeyManagerFactory.getDefaultAlgorithm())
    factory.init(keyStore, null)
    return requireNotNull(factory.keyManagers.filterIsInstance<X509KeyManager>().firstOrNull()) {
      "Android Keystore did not provide an X509 key manager"
    }
  }

  private fun trustManager(certificate: X509Certificate): X509TrustManager {
    val trustStore = KeyStore.getInstance(KeyStore.getDefaultType()).apply {
      load(null, null)
      setCertificateEntry(TRUST_ANCHOR_ALIAS, certificate)
    }
    val factory = TrustManagerFactory.getInstance(TrustManagerFactory.getDefaultAlgorithm())
    factory.init(trustStore)
    return requireNotNull(
      factory.trustManagers.filterIsInstance<X509TrustManager>().firstOrNull(),
    ) {
      "Default trust manager is unavailable"
    }
  }

  private fun runLoopbackMtls(
    serverContext: SSLContext,
    clientContext: SSLContext,
  ): LoopbackMtlsResult {
    val serverSocket = serverContext.serverSocketFactory.createServerSocket(
      0,
      1,
      InetAddress.getLoopbackAddress(),
    ) as SSLServerSocket
    serverSocket.enabledProtocols = arrayOf(LanTransportPolicy.TLS_PROTOCOL)
    serverSocket.needClientAuth = true
    serverSocket.soTimeout = TLS_TIMEOUT_MILLIS
    val executor = Executors.newSingleThreadExecutor()
    var serverResult: Future<Boolean>? = null
    var outcome = LoopbackMtlsOutcome.REJECTED
    try {
      val submittedServerResult = executor.submit<Boolean> {
        (serverSocket.accept() as SSLSocket).use { socket ->
          socket.enabledProtocols = arrayOf(LanTransportPolicy.TLS_PROTOCOL)
          socket.soTimeout = TLS_TIMEOUT_MILLIS
          socket.startHandshake()
          check(socket.session.protocol == LanTransportPolicy.TLS_PROTOCOL)
          val challenge = socket.inputStream.read()
          check(challenge == TLS_PROBE_CHALLENGE)
          socket.outputStream.write(TLS_PROBE_RESPONSE)
          socket.outputStream.flush()
          true
        }
      }
      serverResult = submittedServerResult
      val clientSocket = clientContext.socketFactory.createSocket(
        InetAddress.getLoopbackAddress(),
        serverSocket.localPort,
      ) as SSLSocket
      clientSocket.use { socket ->
        socket.enabledProtocols = arrayOf(LanTransportPolicy.TLS_PROTOCOL)
        socket.soTimeout = TLS_TIMEOUT_MILLIS
        socket.startHandshake()
        check(socket.session.protocol == LanTransportPolicy.TLS_PROTOCOL)
        socket.outputStream.write(TLS_PROBE_CHALLENGE)
        socket.outputStream.flush()
        check(socket.inputStream.read() == TLS_PROBE_RESPONSE)
      }
      outcome = if (submittedServerResult.get(TLS_TIMEOUT_SECONDS, TimeUnit.SECONDS)) {
        LoopbackMtlsOutcome.SUCCEEDED
      } else {
        LoopbackMtlsOutcome.REJECTED
      }
    } catch (failure: Exception) {
      outcome = if (failure.isProbeDeadlineExceeded()) {
        LoopbackMtlsOutcome.TIMED_OUT
      } else {
        LoopbackMtlsOutcome.REJECTED
      }
    }
    val cleanupComplete = confirmProbeExecutorCleanup(
      closeResource = { serverSocket.close() },
      cancelOperation = { serverResult?.cancel(true) },
      shutdownExecutor = { executor.shutdownNow() },
      awaitExecutorTermination = {
        executor.awaitTermination(TLS_TIMEOUT_SECONDS, TimeUnit.SECONDS)
      },
    )
    return LoopbackMtlsResult(outcome, cleanupComplete)
  }

  private enum class LoopbackMtlsOutcome {
    SUCCEEDED,
    TIMED_OUT,
    REJECTED,
  }

  private data class LoopbackMtlsResult(
    val outcome: LoopbackMtlsOutcome,
    val cleanupComplete: Boolean,
  )

  private class SingleAliasKeyManager(
    private val delegate: X509KeyManager,
    private val alias: String,
  ) : X509ExtendedKeyManager() {
    override fun getClientAliases(
      keyType: String?,
      issuers: Array<out Principal>?,
    ): Array<String> = arrayOf(alias)

    override fun chooseClientAlias(
      keyType: Array<out String>?,
      issuers: Array<out Principal>?,
      socket: Socket?,
    ): String = alias

    override fun getServerAliases(
      keyType: String?,
      issuers: Array<out Principal>?,
    ): Array<String> = arrayOf(alias)

    override fun chooseServerAlias(
      keyType: String?,
      issuers: Array<out Principal>?,
      socket: Socket?,
    ): String = alias

    override fun getCertificateChain(alias: String?): Array<X509Certificate>? =
      if (alias == this.alias) delegate.getCertificateChain(alias) else null

    override fun getPrivateKey(alias: String?): PrivateKey? =
      if (alias == this.alias) delegate.getPrivateKey(alias) else null

    override fun chooseEngineClientAlias(
      keyType: Array<out String>?,
      issuers: Array<out Principal>?,
      engine: SSLEngine?,
    ): String = alias

    override fun chooseEngineServerAlias(
      keyType: String?,
      issuers: Array<out Principal>?,
      engine: SSLEngine?,
    ): String = alias
  }

  companion object {
    private const val ANDROID_KEYSTORE = "AndroidKeyStore"
    private const val TRUST_ANCHOR_ALIAS = "docrestore-platform-probe-peer"
    private const val AES_GCM_TRANSFORMATION = "AES/GCM/NoPadding"
    private const val GCM_TAG_BITS = 128
    private const val QR_DIMENSION = 128
    private const val DOCRESTORE_SERVICE_TYPE = "_docrestore._tcp."
    private const val SYSTEM_FOREGROUND_SERVICE_CLASS_NAME =
      "androidx.work.impl.foreground.SystemForegroundService"
    private const val FOREGROUND_SERVICE_DATA_SYNC_PERMISSION =
      "android.permission.FOREGROUND_SERVICE_DATA_SYNC"
    private const val NSD_TIMEOUT_SECONDS = 5L
    private const val CAMERA_TIMEOUT_SECONDS = 5L
    private const val WIFI_TIMEOUT_SECONDS = 5L
    private const val WORK_TIMEOUT_SECONDS = 5L
    private const val TLS_TIMEOUT_SECONDS = 5L
    private const val TLS_TIMEOUT_MILLIS = 5_000
    private const val TLS_PROBE_CHALLENGE = 0x35
    private const val TLS_PROBE_RESPONSE = 0x53
    private const val CERTIFICATE_CLOCK_SKEW_MILLIS = 60_000L
    private const val CERTIFICATE_VALIDITY_MILLIS = 86_400_000L
  }
}
