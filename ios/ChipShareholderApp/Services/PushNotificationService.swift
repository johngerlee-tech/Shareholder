import Foundation
import UIKit
import UserNotifications

final class PushNotificationService {
    static let shared = PushNotificationService()

    private(set) var lastRegisteredToken: String?
    private init() {}

    func requestAuthorizationAndRegister() async -> Bool {
        let center = UNUserNotificationCenter.current()
        do {
            let granted = try await center.requestAuthorization(options: [.alert, .badge, .sound])
            if granted {
                await MainActor.run {
                    UIApplication.shared.registerForRemoteNotifications()
                }
            }
            return granted
        } catch {
            return false
        }
    }

    func syncTokenWithBackend(
        _ token: String,
        weeklyTDCC: Bool = true,
        dailyInst: Bool = true,
        priceAlert: Bool = true
    ) async {
        lastRegisteredToken = token
        try? await APIClient.shared.registerAPNsToken(
            deviceToken: token,
            weeklyTDCC: weeklyTDCC,
            dailyInst: dailyInst,
            priceAlert: priceAlert
        )
    }
}
