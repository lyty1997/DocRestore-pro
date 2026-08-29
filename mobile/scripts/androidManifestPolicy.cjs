// SPDX-FileCopyrightText: 2026 lyty1997
// SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

const LOCAL_NETWORK_PERMISSION = 'android.permission.ACCESS_LOCAL_NETWORK';
const ANDROID_NAMESPACE = 'http://schemas.android.com/apk/res/android';
const SYSTEM_FOREGROUND_SERVICE =
  'androidx.work.impl.foreground.SystemForegroundService';

const OPTIONAL_CAMERA_FEATURES = Object.freeze([
  'android.hardware.camera.any',
  'android.hardware.camera',
  'android.hardware.camera.autofocus',
]);

const REQUIRED_FOREGROUND_PERMISSIONS = Object.freeze([
  'android.permission.FOREGROUND_SERVICE',
  'android.permission.FOREGROUND_SERVICE_DATA_SYNC',
]);

function escapeRegExp(value) {
  return value.replace(/[.*+?^${}()|[\]\\]/gu, '\\$&');
}

function withoutXmlComments(source, path) {
  const uncommented = source.replace(/<!--[\s\S]*?-->/gu, '');
  if (uncommented.includes('<!--') || uncommented.includes('-->')) {
    throw new Error(`${path} 包含无法验证的 XML 注释`);
  }
  return uncommented;
}

function elementStartTags(source, elementName, path) {
  const uncommented = withoutXmlComments(source, path);
  const pattern = new RegExp(
    `<${escapeRegExp(elementName)}(?=\\s|/?>)[^>]*>`,
    'gu',
  );
  return [...uncommented.matchAll(pattern)].map((match) => match[0]);
}

function androidNamespacePrefixes(source, path) {
  const manifests = elementStartTags(source, 'manifest', path);
  if (manifests.length !== 1) {
    throw new Error(`${path} 必须恰有一个 manifest 元素`);
  }
  const declarations = [
    ...(manifests[0] ?? '').matchAll(
      /(?:^|\s)xmlns:([^\s=<>"'/:]+)\s*=\s*(["'])([\s\S]*?)\2/gu,
    ),
  ];
  const prefixes = declarations
    .filter((declaration) => declaration[3] === ANDROID_NAMESPACE)
    .map((declaration) => declaration[1]);
  if (prefixes.length === 0) {
    throw new Error(`${path} 缺少 Android XML namespace`);
  }
  return prefixes;
}

function attributeValues(startTag, name, androidPrefixes) {
  const localName = name.includes(':')
    ? name.slice(name.lastIndexOf(':') + 1)
    : name;
  const qualifiedNames = name.startsWith('android:')
    ? androidPrefixes.map((prefix) => `${prefix}:${localName}`)
    : [localName];
  return qualifiedNames.flatMap((qualifiedName) => {
    const pattern = new RegExp(
      `(?:^|\\s)${escapeRegExp(qualifiedName)}` +
        `\\s*=\\s*(["'])([\\s\\S]*?)\\1`,
      'gu',
    );
    return [...startTag.matchAll(pattern)].map((attribute) => attribute[2]);
  });
}

function requireSingleAttribute(
  startTag,
  name,
  expected,
  path,
  androidPrefixes,
) {
  const actual = attributeValues(startTag, name, androidPrefixes);
  if (actual.length !== 1 || actual[0] !== expected) {
    throw new Error(`${path} 缺少精确属性：${name}=${expected}`);
  }
}

function requireSingleElementAttribute(
  source,
  elementName,
  attributeName,
  expected,
  path,
  androidPrefixes,
) {
  const elements = elementStartTags(source, elementName, path);
  if (elements.length !== 1) {
    throw new Error(`${path} 必须恰有一个 ${elementName} 元素`);
  }
  requireSingleAttribute(
    elements[0] ?? '',
    attributeName,
    expected,
    path,
    androidPrefixes,
  );
}

function namedElements(
  source,
  elementName,
  androidName,
  path,
  androidPrefixes,
) {
  return elementStartTags(source, elementName, path).filter((element) => {
    const names = attributeValues(element, 'android:name', androidPrefixes);
    return names.length === 1 && names[0] === androidName;
  });
}

function requireNamedElementAttribute(
  source,
  elementName,
  androidName,
  attributeName,
  expected,
  path,
  androidPrefixes,
) {
  const elements = namedElements(
    source,
    elementName,
    androidName,
    path,
    androidPrefixes,
  );
  if (elements.length !== 1) {
    throw new Error(
      `${path} 必须恰有一个 ${elementName}[android:name=${androidName}]`,
    );
  }
  requireSingleAttribute(
    elements[0] ?? '',
    attributeName,
    expected,
    path,
    androidPrefixes,
  );
}

function requireNamedElementPresence(
  source,
  elementName,
  androidName,
  expectedPresent,
  path,
  androidPrefixes,
) {
  const count = namedElements(
    source,
    elementName,
    androidName,
    path,
    androidPrefixes,
  ).length;
  const expectedCount = expectedPresent ? 1 : 0;
  if (count !== expectedCount) {
    throw new Error(
      `${path} 的 ${elementName}[android:name=${androidName}] 数量应为 ${expectedCount}，实际为 ${count}`,
    );
  }
}

function requireManifestPackage(
  source,
  expectedPackage,
  path,
  androidPrefixes,
) {
  requireSingleElementAttribute(
    source,
    'manifest',
    'package',
    expectedPackage,
    path,
    androidPrefixes,
  );
}

function validateCapabilityManifest(source, options, path) {
  const {
    expectedPackage,
    expectedTargetSdk,
    expectLocalNetworkPermission,
    instrumentationTargetPackage,
  } = options;
  const androidPrefixes = androidNamespacePrefixes(source, path);

  requireManifestPackage(source, expectedPackage, path, androidPrefixes);
  requireSingleElementAttribute(
    source,
    'uses-sdk',
    'android:targetSdkVersion',
    String(expectedTargetSdk),
    path,
    androidPrefixes,
  );

  for (const feature of OPTIONAL_CAMERA_FEATURES) {
    requireNamedElementAttribute(
      source,
      'uses-feature',
      feature,
      'android:required',
      'false',
      path,
      androidPrefixes,
    );
  }

  for (const permission of REQUIRED_FOREGROUND_PERMISSIONS) {
    requireNamedElementPresence(
      source,
      'uses-permission',
      permission,
      true,
      path,
      androidPrefixes,
    );
  }
  requireNamedElementPresence(
    source,
    'uses-permission',
    LOCAL_NETWORK_PERMISSION,
    expectLocalNetworkPermission,
    path,
    androidPrefixes,
  );
  requireNamedElementAttribute(
    source,
    'service',
    SYSTEM_FOREGROUND_SERVICE,
    'android:foregroundServiceType',
    'dataSync',
    path,
    androidPrefixes,
  );

  const instrumentation = elementStartTags(source, 'instrumentation', path);
  if (instrumentationTargetPackage === undefined) {
    if (instrumentation.length !== 0) {
      throw new Error(`${path} 的 app manifest 不得包含 instrumentation`);
    }
  } else {
    if (instrumentation.length !== 1) {
      throw new Error(`${path} 必须恰有一个 instrumentation 元素`);
    }
    requireSingleAttribute(
      instrumentation[0] ?? '',
      'android:targetPackage',
      instrumentationTargetPackage,
      path,
      androidPrefixes,
    );
  }
}

module.exports = {
  LOCAL_NETWORK_PERMISSION,
  OPTIONAL_CAMERA_FEATURES,
  REQUIRED_FOREGROUND_PERMISSIONS,
  SYSTEM_FOREGROUND_SERVICE,
  validateCapabilityManifest,
};
