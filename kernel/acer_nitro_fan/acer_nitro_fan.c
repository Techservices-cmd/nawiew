// SPDX-License-Identifier: GPL-2.0-or-later
/*
 * acer_nitro_fan: fan control for the Acer Nitro 5 AN515-45
 *
 * The laptop firmware exposes the "AcerGamingFunction" WMI interface that
 * NitroSense uses on Windows. This driver talks to it and exposes a standard
 * hwmon device:
 *
 *   temp1..3_input   CPU, GPU and system temperature (millidegree Celsius)
 *   fan1..2_input    CPU and GPU fan speed (RPM)
 *   pwm1..2          CPU and GPU fan duty cycle (0-255)
 *   pwm1..2_enable   0 = full speed, 1 = manual, 2 = automatic
 *   coolboost        CoolBoost on/off (only when the firmware supports it)
 *
 * The WMI method layout follows the in-kernel acer-wmi driver. No embedded
 * controller registers are touched directly.
 *
 * The fans are put back into automatic mode on unload, shutdown and suspend,
 * and the previous mode is restored on resume.
 */

#define pr_fmt(fmt) KBUILD_MODNAME ": " fmt

#include <linux/acpi.h>
#include <linux/bitfield.h>
#include <linux/bits.h>
#include <linux/device.h>
#include <linux/dmi.h>
#include <linux/hwmon.h>
#include <linux/kernel.h>
#include <linux/math.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/platform_device.h>
#include <linux/pm.h>
#include <linux/slab.h>
#include <linux/sysfs.h>
#include <linux/unaligned.h>
#include <linux/units.h>

#define DRIVER_NAME	"acer_nitro_fan"

#define GAMING_GUID	"7A4DDFE7-5B5D-40B4-8595-4408E0CC7F56"
#define APGE_GUID	"61EF69EA-865C-4BC3-A502-A0DEBA0CB531"

#define GET_SYS_INFO_METHOD		5
#define SET_FAN_BEHAVIOR_METHOD		14
#define GET_FAN_BEHAVIOR_METHOD		15
#define SET_FAN_SPEED_METHOD		16
#define GET_FAN_SPEED_METHOD		17
#define APGE_SET_FUNCTION_METHOD	1
#define APGE_GET_FUNCTION_METHOD	2

#define SYS_INFO_SUPPORTED_SENSORS	0x0000
#define SYS_INFO_SENSOR_READING		0x0001

#define STATUS_MASK			GENMASK_ULL(7, 0)
#define SENSOR_INDEX_MASK		GENMASK(15, 8)
#define SENSOR_VALUE_MASK		GENMASK_ULL(23, 8)
#define SUPPORTED_SENSORS_MASK		GENMASK_ULL(39, 24)

#define FAN_BEHAVIOR_ID_MASK		GENMASK_ULL(15, 0)
#define FAN_BEHAVIOR_SET_CPU_MASK	GENMASK_ULL(17, 16)
#define FAN_BEHAVIOR_SET_GPU_MASK	GENMASK_ULL(23, 22)
#define FAN_BEHAVIOR_GET_CPU_MASK	GENMASK_ULL(9, 8)
#define FAN_BEHAVIOR_GET_GPU_MASK	GENMASK_ULL(15, 14)

#define FAN_SPEED_ID_MASK		GENMASK_ULL(7, 0)
#define FAN_SPEED_VALUE_MASK		GENMASK_ULL(15, 8)
#define FAN_SPEED_MAX			100

#define COOLBOOST_FUNCTION		0x07
#define COOLBOOST_SET_VALUE_MASK	GENMASK_ULL(23, 16)
#define COOLBOOST_GET_QUERY		0x0207
#define COOLBOOST_GET_VALUE_MASK	GENMASK_ULL(15, 8)

/* Fan modes as understood by SetGamingFanBehavior() */
enum nitro_fan_mode {
	NITRO_FAN_MODE_AUTO = 1,
	NITRO_FAN_MODE_MAX = 2,
	NITRO_FAN_MODE_CUSTOM = 3,
};

/* Values of the standard hwmon pwmX_enable attribute */
enum nitro_pwm_enable {
	NITRO_PWM_FULL_SPEED = 0,
	NITRO_PWM_MANUAL = 1,
	NITRO_PWM_AUTO = 2,
};

enum nitro_sensor_id {
	NITRO_SENSOR_CPU_TEMP = 0x01,
	NITRO_SENSOR_CPU_FAN = 0x02,
	NITRO_SENSOR_SYS_TEMP = 0x03,
	NITRO_SENSOR_GPU_FAN = 0x06,
	NITRO_SENSOR_GPU_TEMP = 0x0A,
};

#define NITRO_FAN_COUNT		2
#define NITRO_KNOWN_SENSORS	(BIT(NITRO_SENSOR_CPU_TEMP - 1) | \
				 BIT(NITRO_SENSOR_CPU_FAN - 1) | \
				 BIT(NITRO_SENSOR_SYS_TEMP - 1) | \
				 BIT(NITRO_SENSOR_GPU_FAN - 1) | \
				 BIT(NITRO_SENSOR_GPU_TEMP - 1))

struct nitro_fan_channel {
	u8 fan_id;		/* SetGamingFanSpeed() fan id */
	u8 behavior_bit;	/* SetGamingFanBehavior() fan bitmap */
	u8 rpm_sensor;		/* GetGamingSysInfo() sensor id */
	const char *label;
};

static const struct nitro_fan_channel nitro_fans[NITRO_FAN_COUNT] = {
	{
		.fan_id = 0x01,
		.behavior_bit = BIT(0),
		.rpm_sensor = NITRO_SENSOR_CPU_FAN,
		.label = "CPU",
	},
	{
		.fan_id = 0x04,
		.behavior_bit = BIT(3),
		.rpm_sensor = NITRO_SENSOR_GPU_FAN,
		.label = "GPU",
	},
};

static const u8 nitro_temp_sensors[] = {
	NITRO_SENSOR_CPU_TEMP, NITRO_SENSOR_GPU_TEMP, NITRO_SENSOR_SYS_TEMP,
};

static const char * const nitro_temp_labels[] = { "CPU", "GPU", "System" };

struct nitro_fan_data {
	struct mutex lock;	/* serializes firmware calls and saved state */
	u16 supported;		/* BIT(sensor_id - 1) for every usable sensor */
	bool coolboost_supported;

	/* State saved across suspend */
	u8 saved_mode[NITRO_FAN_COUNT];
	u8 saved_speed[NITRO_FAN_COUNT];
	bool saved_coolboost;
	bool saved_valid;
};

static bool force;
module_param(force, bool, 0444);
MODULE_PARM_DESC(force, "Load on models other than the Nitro AN515-45 (unsafe)");

static struct platform_device *nitro_pdev;

static int nitro_wmi_call(const char *guid, u32 method, u64 in, size_t in_size, u64 *out)
{
	__le64 input = cpu_to_le64(in);
	struct acpi_buffer in_buf = { in_size, &input };
	struct acpi_buffer out_buf = { ACPI_ALLOCATE_BUFFER, NULL };
	union acpi_object *obj;
	acpi_status status;
	u64 value = 0;
	int ret = 0;

	status = wmi_evaluate_method(guid, 0, method, &in_buf, &out_buf);
	if (ACPI_FAILURE(status))
		return -EIO;

	obj = out_buf.pointer;
	if (!obj)
		return -ENODATA;

	switch (obj->type) {
	case ACPI_TYPE_BUFFER:
		if (obj->buffer.length >= sizeof(u64))
			value = get_unaligned_le64(obj->buffer.pointer);
		else if (obj->buffer.length >= sizeof(u32))
			value = get_unaligned_le32(obj->buffer.pointer);
		else
			ret = -EPROTO;
		break;
	case ACPI_TYPE_INTEGER:
		value = obj->integer.value;
		break;
	default:
		ret = -EPROTO;
		break;
	}

	kfree(obj);

	if (!ret && out)
		*out = value;

	return ret;
}

static int nitro_get_sys_info(u32 command, u64 *out)
{
	u64 result;
	int ret;

	ret = nitro_wmi_call(GAMING_GUID, GET_SYS_INFO_METHOD, command, sizeof(u32), &result);
	if (ret)
		return ret;

	if (FIELD_GET(STATUS_MASK, result))
		return -EIO;

	*out = result;
	return 0;
}

static int nitro_read_sensor(u8 sensor, long *val)
{
	u32 command = SYS_INFO_SENSOR_READING | FIELD_PREP(SENSOR_INDEX_MASK, sensor);
	u64 result;
	int ret;

	ret = nitro_get_sys_info(command, &result);
	if (ret)
		return ret;

	*val = FIELD_GET(SENSOR_VALUE_MASK, result);
	return 0;
}

static int nitro_set_fan_mode(int channel, u8 mode)
{
	const struct nitro_fan_channel *fan = &nitro_fans[channel];
	u64 input, result;
	int ret;

	input = FIELD_PREP(FAN_BEHAVIOR_ID_MASK, fan->behavior_bit);
	if (channel == 0)
		input |= FIELD_PREP(FAN_BEHAVIOR_SET_CPU_MASK, mode);
	else
		input |= FIELD_PREP(FAN_BEHAVIOR_SET_GPU_MASK, mode);

	ret = nitro_wmi_call(GAMING_GUID, SET_FAN_BEHAVIOR_METHOD, input, sizeof(u64), &result);
	if (ret)
		return ret;

	return FIELD_GET(STATUS_MASK, result) ? -EIO : 0;
}

static int nitro_get_fan_mode(int channel, u8 *mode)
{
	const struct nitro_fan_channel *fan = &nitro_fans[channel];
	u64 result;
	u8 value;
	int ret;

	ret = nitro_wmi_call(GAMING_GUID, GET_FAN_BEHAVIOR_METHOD, fan->behavior_bit,
			     sizeof(u32), &result);
	if (ret)
		return ret;

	if (FIELD_GET(STATUS_MASK, result))
		return -EIO;

	if (channel == 0)
		value = FIELD_GET(FAN_BEHAVIOR_GET_CPU_MASK, result);
	else
		value = FIELD_GET(FAN_BEHAVIOR_GET_GPU_MASK, result);

	if (value < NITRO_FAN_MODE_AUTO || value > NITRO_FAN_MODE_CUSTOM)
		return -ENXIO;

	*mode = value;
	return 0;
}

static int nitro_set_fan_speed(int channel, u8 percent)
{
	const struct nitro_fan_channel *fan = &nitro_fans[channel];
	u64 input, result;
	int ret;

	if (percent > FAN_SPEED_MAX)
		return -EINVAL;

	input = FIELD_PREP(FAN_SPEED_ID_MASK, fan->fan_id) |
		FIELD_PREP(FAN_SPEED_VALUE_MASK, percent);

	ret = nitro_wmi_call(GAMING_GUID, SET_FAN_SPEED_METHOD, input, sizeof(u64), &result);
	if (ret)
		return ret;

	switch (FIELD_GET(STATUS_MASK, result)) {
	case 0x00:
		return 0;
	case 0x01:
		return -ENODEV;
	case 0x02:
		return -EINVAL;
	default:
		return -ENXIO;
	}
}

static int nitro_get_fan_speed(int channel, u8 *percent)
{
	const struct nitro_fan_channel *fan = &nitro_fans[channel];
	u64 result;
	int ret;

	ret = nitro_wmi_call(GAMING_GUID, GET_FAN_SPEED_METHOD, fan->fan_id, sizeof(u32), &result);
	if (ret)
		return ret;

	if (FIELD_GET(STATUS_MASK, result))
		return -ENODEV;

	*percent = min_t(u8, FIELD_GET(FAN_SPEED_VALUE_MASK, result), FAN_SPEED_MAX);
	return 0;
}

static int nitro_get_coolboost(bool *enabled)
{
	u64 result;
	int ret;

	ret = nitro_wmi_call(APGE_GUID, APGE_GET_FUNCTION_METHOD, COOLBOOST_GET_QUERY,
			     sizeof(u32), &result);
	if (ret)
		return ret;

	if (FIELD_GET(STATUS_MASK, result))
		return -EIO;

	*enabled = FIELD_GET(COOLBOOST_GET_VALUE_MASK, result) == 1;
	return 0;
}

static int nitro_set_coolboost(bool enable)
{
	u64 input = COOLBOOST_FUNCTION | FIELD_PREP(COOLBOOST_SET_VALUE_MASK, enable ? 1 : 0);
	u64 result;
	int ret;

	ret = nitro_wmi_call(APGE_GUID, APGE_SET_FUNCTION_METHOD, input, sizeof(u64), &result);
	if (ret)
		return ret;

	return FIELD_GET(STATUS_MASK, result) ? -EIO : 0;
}

static int nitro_mode_to_pwm_enable(u8 mode)
{
	switch (mode) {
	case NITRO_FAN_MODE_MAX:
		return NITRO_PWM_FULL_SPEED;
	case NITRO_FAN_MODE_CUSTOM:
		return NITRO_PWM_MANUAL;
	default:
		return NITRO_PWM_AUTO;
	}
}

static int nitro_pwm_enable_to_mode(long val, u8 *mode)
{
	switch (val) {
	case NITRO_PWM_FULL_SPEED:
		*mode = NITRO_FAN_MODE_MAX;
		return 0;
	case NITRO_PWM_MANUAL:
		*mode = NITRO_FAN_MODE_CUSTOM;
		return 0;
	case NITRO_PWM_AUTO:
		*mode = NITRO_FAN_MODE_AUTO;
		return 0;
	default:
		return -EINVAL;
	}
}

static void nitro_all_fans_auto(struct nitro_fan_data *data)
{
	int i, ret;

	for (i = 0; i < NITRO_FAN_COUNT; i++) {
		ret = nitro_set_fan_mode(i, NITRO_FAN_MODE_AUTO);
		if (ret)
			pr_warn("could not set %s fan to automatic mode: %d\n",
				nitro_fans[i].label, ret);
	}
}

static umode_t nitro_hwmon_is_visible(const void *drvdata, enum hwmon_sensor_types type,
				      u32 attr, int channel)
{
	const struct nitro_fan_data *data = drvdata;
	u8 sensor;

	switch (type) {
	case hwmon_temp:
		sensor = nitro_temp_sensors[channel];
		return data->supported & BIT(sensor - 1) ? 0444 : 0;
	case hwmon_fan:
		sensor = nitro_fans[channel].rpm_sensor;
		return data->supported & BIT(sensor - 1) ? 0444 : 0;
	case hwmon_pwm:
		sensor = nitro_fans[channel].rpm_sensor;
		return data->supported & BIT(sensor - 1) ? 0644 : 0;
	default:
		return 0;
	}
}

static int nitro_hwmon_read(struct device *dev, enum hwmon_sensor_types type, u32 attr,
			    int channel, long *val)
{
	struct nitro_fan_data *data = dev_get_drvdata(dev);
	u8 mode, percent;
	long raw;
	int ret;

	guard(mutex)(&data->lock);

	switch (type) {
	case hwmon_temp:
		ret = nitro_read_sensor(nitro_temp_sensors[channel], &raw);
		if (ret)
			return ret;
		*val = raw * MILLIDEGREE_PER_DEGREE;
		return 0;
	case hwmon_fan:
		ret = nitro_read_sensor(nitro_fans[channel].rpm_sensor, &raw);
		if (ret)
			return ret;
		*val = raw;
		return 0;
	case hwmon_pwm:
		if (attr == hwmon_pwm_enable) {
			ret = nitro_get_fan_mode(channel, &mode);
			if (ret)
				return ret;
			*val = nitro_mode_to_pwm_enable(mode);
			return 0;
		}
		ret = nitro_get_fan_speed(channel, &percent);
		if (ret)
			return ret;
		*val = DIV_ROUND_CLOSEST(percent * U8_MAX, FAN_SPEED_MAX);
		return 0;
	default:
		return -EOPNOTSUPP;
	}
}

static int nitro_hwmon_read_string(struct device *dev, enum hwmon_sensor_types type, u32 attr,
				   int channel, const char **str)
{
	switch (type) {
	case hwmon_temp:
		*str = nitro_temp_labels[channel];
		return 0;
	case hwmon_fan:
		*str = nitro_fans[channel].label;
		return 0;
	default:
		return -EOPNOTSUPP;
	}
}

static int nitro_hwmon_write(struct device *dev, enum hwmon_sensor_types type, u32 attr,
			     int channel, long val)
{
	struct nitro_fan_data *data = dev_get_drvdata(dev);
	u8 mode, percent;
	int ret;

	if (type != hwmon_pwm)
		return -EOPNOTSUPP;

	guard(mutex)(&data->lock);

	if (attr == hwmon_pwm_enable) {
		ret = nitro_pwm_enable_to_mode(val, &mode);
		if (ret)
			return ret;
		return nitro_set_fan_mode(channel, mode);
	}

	percent = DIV_ROUND_CLOSEST(clamp_val(val, 0, U8_MAX) * FAN_SPEED_MAX, U8_MAX);
	return nitro_set_fan_speed(channel, percent);
}

static const struct hwmon_ops nitro_hwmon_ops = {
	.is_visible = nitro_hwmon_is_visible,
	.read = nitro_hwmon_read,
	.read_string = nitro_hwmon_read_string,
	.write = nitro_hwmon_write,
};

static const struct hwmon_channel_info * const nitro_hwmon_info[] = {
	HWMON_CHANNEL_INFO(temp,
			   HWMON_T_INPUT | HWMON_T_LABEL,
			   HWMON_T_INPUT | HWMON_T_LABEL,
			   HWMON_T_INPUT | HWMON_T_LABEL),
	HWMON_CHANNEL_INFO(fan,
			   HWMON_F_INPUT | HWMON_F_LABEL,
			   HWMON_F_INPUT | HWMON_F_LABEL),
	HWMON_CHANNEL_INFO(pwm,
			   HWMON_PWM_INPUT | HWMON_PWM_ENABLE,
			   HWMON_PWM_INPUT | HWMON_PWM_ENABLE),
	NULL
};

static const struct hwmon_chip_info nitro_chip_info = {
	.ops = &nitro_hwmon_ops,
	.info = nitro_hwmon_info,
};

static ssize_t coolboost_show(struct device *dev, struct device_attribute *attr, char *buf)
{
	struct nitro_fan_data *data = dev_get_drvdata(dev);
	bool enabled;
	int ret;

	scoped_guard(mutex, &data->lock)
		ret = nitro_get_coolboost(&enabled);
	if (ret)
		return ret;

	return sysfs_emit(buf, "%d\n", enabled);
}

static ssize_t coolboost_store(struct device *dev, struct device_attribute *attr,
			       const char *buf, size_t count)
{
	struct nitro_fan_data *data = dev_get_drvdata(dev);
	bool enable;
	int ret;

	ret = kstrtobool(buf, &enable);
	if (ret)
		return ret;

	scoped_guard(mutex, &data->lock)
		ret = nitro_set_coolboost(enable);
	if (ret)
		return ret;

	return count;
}

static DEVICE_ATTR_RW(coolboost);

static struct attribute *nitro_extra_attrs[] = {
	&dev_attr_coolboost.attr,
	NULL
};

static umode_t nitro_extra_is_visible(struct kobject *kobj, struct attribute *attr, int n)
{
	struct device *dev = kobj_to_dev(kobj);
	struct nitro_fan_data *data = dev_get_drvdata(dev);

	if (attr == &dev_attr_coolboost.attr && !data->coolboost_supported)
		return 0;

	return attr->mode;
}

static const struct attribute_group nitro_extra_group = {
	.attrs = nitro_extra_attrs,
	.is_visible = nitro_extra_is_visible,
};

static const struct attribute_group *nitro_extra_groups[] = {
	&nitro_extra_group,
	NULL
};

static void nitro_restore_auto(void *arg)
{
	struct nitro_fan_data *data = arg;

	guard(mutex)(&data->lock);
	nitro_all_fans_auto(data);
	if (data->coolboost_supported)
		nitro_set_coolboost(false);
}

static int __init nitro_fan_probe(struct platform_device *pdev)
{
	struct device *dev = &pdev->dev;
	struct nitro_fan_data *data;
	struct device *hwmon;
	bool coolboost;
	long reading;
	u64 result;
	int ret;

	data = devm_kzalloc(dev, sizeof(*data), GFP_KERNEL);
	if (!data)
		return -ENOMEM;

	ret = devm_mutex_init(dev, &data->lock);
	if (ret)
		return ret;

	ret = nitro_get_sys_info(SYS_INFO_SUPPORTED_SENSORS, &result);
	if (!ret)
		data->supported = FIELD_GET(SUPPORTED_SENSORS_MASK, result) & NITRO_KNOWN_SENSORS;

	if (ret || !data->supported) {
		dev_notice(dev, "firmware did not report its sensors (%d), probing all\n", ret);
		data->supported = NITRO_KNOWN_SENSORS;
	}

	/* A working CPU temperature reading proves that the interface responds */
	ret = nitro_read_sensor(NITRO_SENSOR_CPU_TEMP, &reading);
	if (ret)
		return dev_err_probe(dev, -ENODEV, "gaming WMI interface does not respond (%d)\n",
				     ret);

	data->coolboost_supported = !nitro_get_coolboost(&coolboost);
	dev_info(dev, "sensors 0x%04x, CoolBoost %s\n", data->supported,
		 data->coolboost_supported ? "available" : "not available");

	/* Registered before hwmon, so it runs after hwmon is gone */
	ret = devm_add_action(dev, nitro_restore_auto, data);
	if (ret)
		return ret;

	platform_set_drvdata(pdev, data);

	hwmon = devm_hwmon_device_register_with_info(dev, DRIVER_NAME, data, &nitro_chip_info,
						     nitro_extra_groups);
	return PTR_ERR_OR_ZERO(hwmon);
}

static void nitro_fan_shutdown(struct platform_device *pdev)
{
	nitro_restore_auto(platform_get_drvdata(pdev));
}

static int nitro_fan_suspend(struct device *dev)
{
	struct nitro_fan_data *data = dev_get_drvdata(dev);
	int i;

	guard(mutex)(&data->lock);

	data->saved_valid = true;
	for (i = 0; i < NITRO_FAN_COUNT; i++) {
		if (nitro_get_fan_mode(i, &data->saved_mode[i]) ||
		    nitro_get_fan_speed(i, &data->saved_speed[i]))
			data->saved_valid = false;
	}
	if (!data->coolboost_supported || nitro_get_coolboost(&data->saved_coolboost))
		data->saved_coolboost = false;

	/* Do not let the fans spin at a fixed speed while the lid is closed */
	nitro_all_fans_auto(data);

	return 0;
}

static int nitro_fan_resume(struct device *dev)
{
	struct nitro_fan_data *data = dev_get_drvdata(dev);
	int i, ret;

	guard(mutex)(&data->lock);

	if (data->saved_coolboost)
		nitro_set_coolboost(true);

	if (!data->saved_valid)
		return 0;

	for (i = 0; i < NITRO_FAN_COUNT; i++) {
		if (data->saved_mode[i] == NITRO_FAN_MODE_AUTO)
			continue;
		if (data->saved_mode[i] == NITRO_FAN_MODE_CUSTOM)
			nitro_set_fan_speed(i, data->saved_speed[i]);
		ret = nitro_set_fan_mode(i, data->saved_mode[i]);
		if (ret)
			dev_warn(dev, "could not restore %s fan mode: %d\n", nitro_fans[i].label,
				 ret);
	}

	return 0;
}

static DEFINE_SIMPLE_DEV_PM_OPS(nitro_fan_pm_ops, nitro_fan_suspend, nitro_fan_resume);

static struct platform_driver nitro_fan_driver = {
	.driver = {
		.name = DRIVER_NAME,
		.pm = pm_sleep_ptr(&nitro_fan_pm_ops),
	},
	.shutdown = nitro_fan_shutdown,
};

static const struct dmi_system_id nitro_fan_dmi_table[] __initconst = {
	{
		.ident = "Acer Nitro AN515-45",
		.matches = {
			DMI_MATCH(DMI_SYS_VENDOR, "Acer"),
			DMI_MATCH(DMI_PRODUCT_NAME, "Nitro AN515-45"),
		},
	},
	{ }
};
MODULE_DEVICE_TABLE(dmi, nitro_fan_dmi_table);

static int __init nitro_fan_init(void)
{
	if (!dmi_check_system(nitro_fan_dmi_table)) {
		if (!force)
			return -ENODEV;
		pr_warn("loading on an unsupported model because force=1\n");
	}

	if (!wmi_has_guid(GAMING_GUID)) {
		pr_err("AcerGamingFunction WMI interface not found\n");
		return -ENODEV;
	}

	nitro_pdev = platform_create_bundle(&nitro_fan_driver, nitro_fan_probe, NULL, 0, NULL, 0);
	return PTR_ERR_OR_ZERO(nitro_pdev);
}
module_init(nitro_fan_init);

static void __exit nitro_fan_exit(void)
{
	platform_device_unregister(nitro_pdev);
	platform_driver_unregister(&nitro_fan_driver);
}
module_exit(nitro_fan_exit);

MODULE_AUTHOR("Nawiew contributors");
MODULE_DESCRIPTION("Fan control for the Acer Nitro 5 AN515-45");
MODULE_LICENSE("GPL");
MODULE_VERSION("1.0.1");
