import Foundation

@MainActor
final class SettingsViewModel: ObservableObject {
    @Published var alerts: [AlertRule] = []
    @Published var trackedBrokers: [TrackedBroker] = []
    @Published var isLoading: Bool = false
    @Published var statusMessage: String?

    func loadAll() async {
        isLoading = true
        defer { isLoading = false }
        async let aTask = APIClient.shared.fetchAlerts()
        async let bTask = APIClient.shared.fetchTrackedBrokers()
        alerts = await aTask
        trackedBrokers = await bTask
    }

    func createAlert(stockId: String, stockName: String, alertType: String, threshold: Double) async {
        if let created = await APIClient.shared.createAlert(
            stockId: stockId, stockName: stockName, alertType: alertType, threshold: threshold
        ) {
            alerts.insert(created, at: 0)
            statusMessage = "已新增 \(created.stockName) 通知規則"
        } else {
            let local = AlertRule(
                id: Int.random(in: 1000...9999),
                stockId: stockId,
                stockName: stockName.isEmpty ? stockId : stockName,
                alertType: alertType,
                thresholdValue: threshold,
                isEnabled: true,
                createdAt: ISO8601DateFormatter().string(from: Date())
            )
            alerts.insert(local, at: 0)
            statusMessage = "已於本機新增通知規則"
        }
    }

    func deleteAlert(_ rule: AlertRule) async {
        await APIClient.shared.deleteAlert(id: rule.id)
        alerts.removeAll { $0.id == rule.id }
    }

    func addBroker(code: String, name: String, note: String) async {
        if let created = await APIClient.shared.addTrackedBroker(code: code, name: name, note: note) {
            trackedBrokers.insert(created, at: 0)
        } else {
            let local = TrackedBroker(
                id: Int.random(in: 1000...9999),
                brokerCode: code,
                brokerName: name,
                note: note,
                createdAt: ISO8601DateFormatter().string(from: Date())
            )
            trackedBrokers.insert(local, at: 0)
        }
    }

    func removeBroker(_ broker: TrackedBroker) async {
        await APIClient.shared.removeTrackedBroker(id: broker.id)
        trackedBrokers.removeAll { $0.id == broker.id }
    }
}
