import 'base/permission_service_base.dart';
import 'base/speaker_service_base.dart';
import 'base/voice_assistant_service_base.dart';
import 'platform/macos_permission_service.dart';
import 'platform/macos_speaker_service.dart';
import 'platform/macos_voice_assistant_service.dart';

/// Jarvis is a macOS-only product; these are the only implementations.
class ServiceFactory {
  static PermissionServiceBase? _permissionService;
  static SpeakerServiceBase? _speakerService;
  static VoiceAssistantServiceBase? _voiceAssistantService;

  static PermissionServiceBase get permissionService {
    _permissionService ??= MacOSPermissionService();
    return _permissionService!;
  }

  static SpeakerServiceBase get speakerService {
    _speakerService ??= MacOSSpeakerService();
    return _speakerService!;
  }

  static VoiceAssistantServiceBase get voiceAssistantService {
    _voiceAssistantService ??= MacOSVoiceAssistantService();
    return _voiceAssistantService!;
  }
}
