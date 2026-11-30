import 'package:flet/flet.dart';
import 'package:flutter/services.dart';

class Extension extends FletExtension {
  @override
  FletService? createService(Control control) =>
      control.type == 'CaresaarAlarm' ? _AlarmService(control: control) : null;
}

class _AlarmService extends FletService {
  _AlarmService({required super.control});

  static const _channel = MethodChannel('org.caresaar.reminders/alarm');

  @override
  void init() {
    super.init();
    control.addInvokeMethodListener(_invokeMethod);
    _channel.setMethodCallHandler((call) async {
      if (call.method == 'notificationTap') {
        control.triggerEvent('notification_tap');
      }
    });
  }

  @override
  void dispose() {
    _channel.setMethodCallHandler(null);
    control.removeInvokeMethodListener(_invokeMethod);
    super.dispose();
  }

  Future<dynamic> _invokeMethod(String name, dynamic args) =>
      _channel.invokeMethod<dynamic>(name, args);
}
