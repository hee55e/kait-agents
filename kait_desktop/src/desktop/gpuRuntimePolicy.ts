const { envFlagEnabled } = require("./runtimePerformancePolicy");

type DesktopGpuRuntimePolicy = {
  disableHardwareAcceleration: boolean;
  forceGpuRasterization: boolean;
  unsafeGpuMode: boolean;
};

function resolveDesktopGpuRuntimePolicy(
  env: Record<string, string | undefined> = process.env
): DesktopGpuRuntimePolicy {
  const disableHardwareAcceleration = envFlagEnabled(
    env["KAIT_DESKTOP_DISABLE_GPU"],
    false
  );

  return {
    disableHardwareAcceleration,
    forceGpuRasterization:
      !disableHardwareAcceleration &&
      envFlagEnabled(env["KAIT_DESKTOP_FORCE_GPU_RASTERIZATION"], false),
    unsafeGpuMode:
      !disableHardwareAcceleration &&
      envFlagEnabled(env["KAIT_DESKTOP_UNSAFE_GPU_MODE"], false),
  };
}

module.exports = {
  resolveDesktopGpuRuntimePolicy,
};
