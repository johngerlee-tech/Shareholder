import Foundation

@MainActor
final class StrategyViewModel: ObservableObject {
    @Published var presets: [StrategyPreset] = []
    @Published var selectedPresetId: String = "thousand_lot_core"
    @Published var screenResult: StrategyScreenResponse?
    @Published var isLoading: Bool = false

    // 自訂複合篩選參數
    @Published var customMode: Bool = false
    @Published var customRequest = StrategyScreenRequest(
        majorThresholdLots: 1000,
        minMajorWowPct: 0.1,
        minMajorUpWeeks: 2,
        requireMinorDown: true,
        requireInsiderStable: true,
        minInst5dNet: 300,
        minForeignTrustBuyDays: 1,
        excludeLowVolume: true
    )

    func loadPresetsAndRun() async {
        isLoading = true
        defer { isLoading = false }
        presets = await APIClient.shared.fetchStrategyPresets()
        await runSelectedStrategy()
    }

    func runSelectedStrategy() async {
        isLoading = true
        defer { isLoading = false }
        if customMode {
            var req = customRequest
            req.presetId = nil
            screenResult = await APIClient.shared.runStrategyScreen(req)
        } else {
            screenResult = await APIClient.shared.runStrategyScreen(
                StrategyScreenRequest(presetId: selectedPresetId)
            )
        }
    }
}
