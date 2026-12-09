"""The names of a charger's observations by their number.

The state of a charger comes from the service as numbered values without names. These are the
names from Zaptec's own table of constants (GET /api/constants, version 6.5.8, read 2026-12-09):
NAMES is the general table, NAMES_BY_DEVICE holds what a kind of device names differently or has
on top of it. The kinds are those of DEVICE_TYPES in client.py.
"""

NAMES = {
    -100: 'AuthorizationCache', -3: 'IsOcppConnected', -2: 'IsOnline', -1: 'Pulse', 0: 'Unknown', 1: 'OfflineMode', 100:
    'Capabilities', 110: 'ProductName', 111: 'ArenaId', 120: 'AuthenticationRequired', 130: 'PaymentActive', 131:
    'PaymentCurrency', 132: 'PaymentSessionUnitPrice', 133: 'PaymentEnergyUnitPrice', 134: 'PaymentTimeUnitPrice', 150:
    'CommunicationMode', 151: 'PermanentCableLock', 152: 'ProductCode', 153: 'HmiBrightness', 154: 'LockCableWhenConnected',
    155: 'SoftStartDisabled', 156: 'FirmwareApiHost', 157: 'DpsAssignedIotHub', 158: 'DpsScopeId', 159: 'IoTHubOverride', 161:
    'ISO15118Enabled', 162: 'ISO15118Use5percentPilot', 170: 'MIDBlinkEnabled', 180: 'ProductionTesterEnabled', 181:
    'ProductionTestStationOverride', 201: 'TemperatureInternal5', 202: 'TemperatureInternal6', 203:
    'TemperatureInternalLimit', 205: 'TemperaturePowerBoard', 241: 'TemperatureInternalMaxLimit', 270: 'Humidity', 280:
    'TamperCover', 501: 'VoltagePhase1', 502: 'VoltagePhase2', 503: 'VoltagePhase3', 507: 'CurrentPhase1', 508:
    'CurrentPhase2', 509: 'CurrentPhase3', 510: 'ChargerMaxCurrent', 511: 'ChargerMinCurrent', 512: 'ActivePhases', 513:
    'TotalChargePower', 515: 'RcdCurrent', 517: 'Internal12vCurrent', 518: 'PowerFactor', 519: 'SetPhases', 520: 'MaxPhases',
    522: 'ChargerOfflinePhase', 523: 'ChargerOfflineCurrent', 527: 'DetectedMaxPhases', 528: 'DetectedMaxCurrent', 529:
    'DetectedCurrentLimitReason', 540: 'RcdCalibration', 541: 'RcdCalibrationNoise', 542: 'ManualRcdTest', 553:
    'TotalChargePowerSession', 554: 'SignedMeterValue', 555: 'SignedMeterValueInterval', 560:
    'SessionEnergyCountExportActive', 561: 'SessionEnergyCountExportReactive', 562: 'SessionEnergyCountImportActive', 563:
    'SessionEnergyCountImportReactive', 570: 'SoftStartTime', 701: 'ChargeDuration', 702: 'ChargeMode', 703:
    'ChargePilotLevelInstant', 704: 'ChargePilotLevelAverage', 706: 'PilotVsProximityTime', 708: 'ChargeCurrentSet', 710:
    'ChargerOperationMode', 711: 'IsEnabled', 712: 'IsStandAlone', 713: 'ChargerCurrentUserUuidDeprecated', 714: 'CableType',
    715: 'NetworkType', 716: 'DetectedCar', 717: 'GridTestResult', 718: 'FinalStopActive', 719: 'AuthorizationTimeout', 720:
    'TariffText', 721: 'SessionIdentifier', 722: 'ChargerCurrentUserUuid', 723: 'CompletedSession', 724:
    'PlugAndChargeAuthorizeRequest', 725: 'RejectedUserUuid', 750: 'NewChargeCard', 751: 'AuthenticationListVersion', 752:
    'EnabledNfcTechnologies', 753: 'LteRoamingDisabled', 760: 'Location', 761: 'TimeZone', 762: 'TimeSchedule', 763:
    'NextScheduleEvent', 764: 'MaxStartDelay', 765: 'TimeScheduleSource', 800: 'InstallationId', 801: 'RoutingId', 803:
    'Notifications', 804: 'Warnings', 805: 'DiagnosticsMode', 807: 'InternalDiagnosticsLog', 808: 'DiagnosticsString', 809:
    'CommunicationSignalStrength', 810: 'CloudConnectionStatus', 811: 'McuResetSource', 812: 'McuRxErrors', 813:
    'McuToVariscitePacketErrors', 814: 'VarisciteToMcuPacketErrors', 816: 'MIDFaultFlags', 817: 'RelayWeldedFlags', 818:
    'RestartReason', 820: 'UptimeVariscite', 821: 'UptimeMCU', 823: 'CertificateVersion', 830: 'SecurityLog', 850:
    'CarSessionLog', 851: 'CommunicationModeConfigurationInconsistency', 852: 'RawPilotMonitor', 853:
    'IT3PhaseDiagnosticsLog', 854: 'PilotTestResults', 855: 'UnconditionalNfcDetectionIndication', 856:
    'EnableLteDetailedSignalStrength', 857: 'EnableLocalNetworkMaintenance', 858: 'EnablePingCloud', 859: 'PingCloudInterval',
    860: 'SessionController', 861: 'OcppNativeUrl', 862: 'OcppNativeCbId', 865: 'OcppNativeSecurityProfile', 866:
    'OcppNativeConnected', 867: 'OcppTunnelCall', 868: 'OcppNativeZaptecLoadBalancingEnabled', 869:
    'OcppNativeOnePhaseChargingPhase', 870: 'OcppSettingsVersion', 899: 'EmcTestCounter', 900: 'ProductionTestResults', 901:
    'PostProductionTestResults', 908: 'SmartMainboardSoftwareApplicationVersion', 909:
    'SmartMainboardSoftwareBootloaderVersion', 911: 'SmartComputerSoftwareApplicationVersion', 912:
    'SmartComputerSoftwareBootloaderVersion', 913: 'SmartComputerHardwareVersion', 914:
    'MIDLegallyRelevantSoftwareIdentifier', 920: 'PlcPibVersionGrid', 921: 'PlcPibVersionEV', 930: 'AppliedImageUpdates', 931:
    'FailedImageUpdates', 950: 'MacMain', 951: 'MacPlcModuleGrid', 952: 'MacWiFi', 953: 'MacPlcModuleEv', 960: 'LteImsi', 961:
    'LteMsisdn', 962: 'LteIccid', 963: 'LteImei', 964: 'LteVersion', 965: 'LteDetailedSignalStrength', 966: 'LteRuntimeStats',
    970: 'ProductionTestStationNumber', 980: 'MIDCalibration', 981: 'MIDPublicKey', 982: 'MIDCalibrationID'}

NAMES_BY_DEVICE = {
    'Apollo': {
        -1000: 'WaitingReasons', 145: 'TransmitInterval', 146: 'TransmitChangeLevel', 147: 'PulseInterval', 160:
        'DpsScopeIdSource', 202: 'TemperatureEMeterPhase1', 204: 'TemperatureEMeterPhase2', 205: 'TemperatureEMeterPhase3',
        206: 'TemperatureTM', 207: 'TemperatureTM2', 220: 'TemperatureSessionMaxAir', 221: 'TemperatureSessionMaxBoard', 281:
        'TamperCoverValue', 516: 'Internal12vVoltage', 526: 'VoltageBeforeRelay', 544: 'MaxCurrentConfigurationSource', 545:
        'SwitchPosition', 546: 'ChargeCurrentInstallationMaxLimit', 547: 'StandAloneCurrent', 548: 'PhaseRotation', 705:
        'ProximityPilotAnalogValue', 732: 'OvercurrentWarningValue', 733: 'OverrideNetworkType', 734:
        'IT3OptimizationEnabled', 749: 'NrOfChargeCards', 802: 'ChargePointName', 813: 'McuToESPPacketErrors', 814:
        'ESPToMcuPacketErrors', 815: 'ESPResetSource', 820: 'UptimeESP', 822: 'DataUsage', 863: 'OcppNativeAuthorizationKey',
        864: 'OcppNativeAuthorizationKeyFromZaptec', 876: 'LockMotorDiagnostics', 877: 'LockMotorCurrents', 916:
        'SourceVersion', 917: 'HwIdMainBoard', 918: 'HwIdPowerBoard', 970: 'FactoryTestStage', 985: 'Internal5vVoltage', 986:
        'HwIdMainBoardVoltage', 987: 'HwIdPowerBoardVoltage'},
    'HomeApm': {
        -500: 'ReadingUpdate', 101: 'EnergyTransmitterCapabilities', 815: 'ESPResetSource', 911: 'SoftwareApplicationVersion',
        913: 'HardwareVersion', 916: 'SourceVersion', 1000: 'AMSMeterId', 1001: 'AMSMeterType', 1002:
        'AMSObisListVersionIdentifier', 1003: 'ScalingFactor', 1010: 'AMSHourlyEnergyImport', 1011: 'AMSHourlyEnergyExport',
        1012: 'AMSHourlyReactiveEnergyImport', 1013: 'AMSHourlyReactiveEnergyExport', 1020: 'AMSCumulativeEnergyImport', 1021:
        'AMSCumulativeEnergyExport', 1022: 'AMSCumulativeReactiveEnergyImport', 1023: 'AMSCumulativeReactiveEnergyExport',
        1121: 'EnergyLevel', 1130: 'DSMRP1Version', 1131: 'GridControlLevel', 1133: 'SenseStatusMessage', 1134:
        'TransmitIntervalSensorReading', 1135: 'TransmitThresholdSensorReading', 1136: 'MaxCurrentSensorReading', 1137:
        'CurrentAveragingTimespanSensorReading', 1140: 'PinCode', 1144: 'EMeterUartLinkParameters', 1145: 'ESPRevision', 1146:
        'OTAStatus', 1147: 'HourlyTotalDataSent', 1148: 'HourlyTotalDataReceived', 1160: 'PowerAveragingPeriod', 1161:
        'ActivePowerKw', 1170: 'EmeterRawData'},
    'GenericApm': {
        -500: 'ReadingUpdate', 101: 'EnergyTransmitterCapabilities', 815: 'ESPResetSource', 911: 'SoftwareApplicationVersion',
        913: 'HardwareVersion', 916: 'SourceVersion', 1000: 'MeterId', 1001: 'MeterType', 1004: 'CTRatioL1', 1005:
        'CTRatioL2', 1006: 'CTRatioL3', 1122: 'VoltageEnergyLevel', 1131: 'GridControlLevel', 1133: 'SenseStatusMessage',
        1134: 'TransmitIntervalSensorReading', 1135: 'TransmitThresholdSensorReading', 1136: 'MaxCurrentSensorReading', 1137:
        'CurrentAveragingTimespanSensorReading', 1140: 'PinCode', 1144: 'EMeterUartLinkParameters', 1145: 'ESPRevision', 1146:
        'OTAStatus', 1147: 'HourlyTotalDataSent', 1148: 'HourlyTotalDataReceived', 1160: 'PowerAveragingPeriod', 1161:
        'ActivePowerKw', 1170: 'EmeterRawData'},
    'TicApm': {
        -500: 'ReadingUpdate', 101: 'EnergyTransmitterCapabilities', 815: 'ESPResetSource', 911: 'SoftwareApplicationVersion',
        913: 'HardwareVersion', 916: 'SourceVersion', 1000: 'MeterId', 1001: 'MeterType', 1122: 'VoltageEnergyLevel', 1133:
        'SenseStatusMessage', 1134: 'TransmitIntervalSensorReading', 1135: 'TransmitThresholdSensorReading', 1136:
        'MaxCurrentSensorReading', 1137: 'CurrentAveragingTimespanSensorReading', 1140: 'PinCode', 1144:
        'EMeterUartLinkParameters', 1145: 'ESPRevision', 1146: 'OTAStatus', 1147: 'HourlyTotalDataSent', 1148:
        'HourlyTotalDataReceived', 1150: 'TicSubscribedPowerLimitKva', 1151: 'TicPeakActive', 1152: 'TicContractType', 1160:
        'PowerAveragingPeriod', 1162: 'ApparentPowerKva', 1170: 'EmeterRawData'},
}


def name_of(number, device=None):
    """The name of observation `number` on a device of kind `device`; None when the table has none."""
    return NAMES_BY_DEVICE.get(device, {}).get(number) or NAMES.get(number)
