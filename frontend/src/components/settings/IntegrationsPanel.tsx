import { ChatBotSection } from '../ChatBotSection'
import { ApiTokensPanel } from './ApiTokensPanel'
import { Dida365Panel } from './Dida365Panel'
import { AmazonAdsPanel } from './AmazonAdsPanel'
import { WorkplaceCliPanel } from './WorkplaceCliPanel'
import { CustomMcpPanel } from './CustomMcpPanel'
import { OpenPlatformPanel } from './OpenPlatformPanel'

export function IntegrationsPanel({
  isAdmin = false,
}: {
  isAdmin?: boolean
}) {
  return (
    <div className="space-y-4">
      <AmazonAdsPanel />
      <ApiTokensPanel />
      <OpenPlatformPanel isAdmin={isAdmin} />
      <ChatBotSection isAdmin={isAdmin} />
      <WorkplaceCliPanel isAdmin={isAdmin} />
      <WorkplaceCliPanel isAdmin={isAdmin} google />
      <Dida365Panel />
      <CustomMcpPanel isAdmin={isAdmin} />
    </div>
  )
}
