using System.Text.Json;
using System.Security.Principal;
using LibreHardwareMonitor.Hardware;
using LibreHardwareMonitor.PawnIo;
using System.Runtime.Versioning;

namespace Southbridge.SensorHost;

[SupportedOSPlatform("windows")]
internal static class Program
{
    private static int Main()
    {
        var result = new CpuTemperatureResult(null, null);
        var computer = new Computer { IsCpuEnabled = true };
        var runningAsAdministrator = new WindowsPrincipal(WindowsIdentity.GetCurrent())
            .IsInRole(WindowsBuiltInRole.Administrator);
        try
        {
            computer.Open();
            var cpuFound = false;
            foreach (var hardware in computer.Hardware)
            {
                if (hardware.HardwareType != HardwareType.Cpu)
                {
                    continue;
                }

                cpuFound = true;
                UpdateTree(hardware);
                var sensors = EnumerateTree(hardware)
                    .SelectMany(item => item.Sensors)
                    .Where(sensor => sensor.SensorType == SensorType.Temperature)
                    .ToArray();
                var temperatures = sensors
                    .Select(sensor => sensor.Value)
                    .Where(value => value is > 0 and < 130)
                    .Select(value => (float)value!.Value)
                    .ToArray();

                if (temperatures.Length > 0)
                {
                    result = new CpuTemperatureResult(temperatures.Max(), null);
                    break;
                }
                result = new CpuTemperatureResult(
                    null,
                    $"CPU '{hardware.Name}' was found, but it exposed no live temperature values " +
                    $"({sensors.Length} temperature sensor(s); PawnIO installed={PawnIo.IsInstalled}, " +
                    $"version={PawnIo.Version ?? new Version(0, 0)}, " +
                    $"runningAsAdministrator={runningAsAdministrator})."
                );
            }
            if (!cpuFound || result.CpuTemperature == null)
            {
                // Fallback 1: Windows WMI ThermalZone Information (works unprivileged on Windows)
                var wmiTemp = TryGetWmiThermalZone();
                if (wmiTemp != null)
                {
                    result = new CpuTemperatureResult(wmiTemp, null);
                }
                else
                {
                    // Fallback 2: Core Temp shared memory (if running)
                    var sharedMemTemp = TryGetCoreTempSharedMemory();
                    if (sharedMemTemp != null)
                    {
                        result = new CpuTemperatureResult(sharedMemTemp, null);
                    }
                    else if (!cpuFound)
                    {
                        result = new CpuTemperatureResult(null, "No CPU hardware was exposed by the sensor provider.");
                    }
                }
            }
        }
        catch (Exception exc)
        {
            var fallback = TryGetWmiThermalZone() ?? TryGetCoreTempSharedMemory();
            if (fallback != null)
            {
                result = new CpuTemperatureResult(fallback, null);
            }
            else
            {
                result = new CpuTemperatureResult(null, $"Sensor provider error: {exc.GetType().Name}: {exc.Message}");
            }
        }
        finally
        {
            try { computer.Close(); }
            catch { /* best-effort close */ }
        }

        Console.Out.WriteLine(JsonSerializer.Serialize(
            result,
            new JsonSerializerOptions { PropertyNamingPolicy = JsonNamingPolicy.CamelCase }));
        return 0;
    }

    private static float? TryGetWmiThermalZone()
    {
        try
        {
            using var searcher = new System.Management.ManagementObjectSearcher(
                "SELECT Name, Temperature, HighPrecisionTemperature FROM Win32_PerfFormattedData_Counters_ThermalZoneInformation"
            );
            var temps = new List<float>();
            foreach (var item in searcher.Get())
            {
                var hp = item["HighPrecisionTemperature"];
                if (hp != null)
                {
                    var kelvinTenths = Convert.ToDouble(hp);
                    var celsius = (float)((kelvinTenths / 10.0) - 273.15);
                    if (celsius is > 10.0f and < 125.0f)
                    {
                        temps.Add(celsius);
                    }
                }
            }
            if (temps.Count > 0) return temps.Max();
        }
        catch { /* WMI counter unavailable */ }

        try
        {
            using var searcher = new System.Management.ManagementObjectSearcher(
                "root\\WMI",
                "SELECT CurrentTemperature FROM MSAcpi_ThermalZoneTemperature"
            );
            var temps = new List<float>();
            foreach (var item in searcher.Get())
            {
                var cur = item["CurrentTemperature"];
                if (cur != null)
                {
                    var kelvinTenths = Convert.ToDouble(cur);
                    var celsius = (float)((kelvinTenths / 10.0) - 273.15);
                    if (celsius is > 10.0f and < 125.0f)
                    {
                        temps.Add(celsius);
                    }
                }
            }
            if (temps.Count > 0) return temps.Max();
        }
        catch { /* ACPI thermal zone unavailable */ }

        return null;
    }

    private static float? TryGetCoreTempSharedMemory()
    {
        try
        {
            using var mmf = System.IO.MemoryMappedFiles.MemoryMappedFile.OpenExisting(
                "CoreTempMappingObject",
                System.IO.MemoryMappedFiles.MemoryMappedFileRights.Read
            );
            using var accessor = mmf.CreateViewAccessor(0, 1024, System.IO.MemoryMappedFiles.MemoryMappedFileAccess.Read);
            // Core Temp mapping struct:
            // uiLoad[256], uiTjMax[128], uiCoreCnt, uiCPUCnt, fTemp[256] (floats)
            // uiLoad = 256 * 4 = 1024 bytes. uiTjMax = 128 * 4 = 512 bytes. uiCoreCnt = 4, uiCPUCnt = 4.
            // Offset to fTemp is at 1024 + 512 + 4 + 4 = 1544 bytes.
            using var fullAccessor = mmf.CreateViewAccessor(0, 4096, System.IO.MemoryMappedFiles.MemoryMappedFileAccess.Read);
            var coreCount = fullAccessor.ReadUInt32(1024 + 512);
            if (coreCount is > 0 and <= 128)
            {
                var temps = new List<float>();
                for (int i = 0; i < coreCount; i++)
                {
                    var t = fullAccessor.ReadSingle(1544 + (i * 4));
                    if (t is > 10.0f and < 125.0f) temps.Add(t);
                }
                if (temps.Count > 0) return temps.Max();
            }
        }
        catch { /* Core Temp shared memory not running */ }
        return null;
    }

    private static IEnumerable<IHardware> EnumerateTree(IHardware hardware)
    {
        yield return hardware;
        foreach (var child in hardware.SubHardware)
        {
            foreach (var descendant in EnumerateTree(child))
            {
                yield return descendant;
            }
        }
    }

    private static void UpdateTree(IHardware hardware)
    {
        hardware.Update();
        foreach (var child in hardware.SubHardware)
        {
            UpdateTree(child);
        }
    }

    private sealed record CpuTemperatureResult(float? CpuTemperature, string? Error);
}
