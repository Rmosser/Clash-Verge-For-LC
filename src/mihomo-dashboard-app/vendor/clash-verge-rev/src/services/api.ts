import { vergeInvoke } from '@root/browser/runtime'

interface IpInfo {
  ip: string
  country_code: string
  country: string
  region: string
  city: string
  organization: string
  asn: number
  asn_organization: string
  longitude: number
  latitude: number
  timezone: string
}

// Only the host can probe through its loopback proxy. Keep credentials there.
export const getIpInfo = async (): Promise<IpInfo & { lastFetchTs: number }> => {
  const result = await vergeInvoke<
    | { status: 'success'; payload: IpInfo; lastFetchTs: number }
    | { status: 'error'; errorMessage: string }
  >('get_ip_info', {})
  if (result.status !== 'success') throw new Error(result.errorMessage)
  return { ...result.payload, lastFetchTs: result.lastFetchTs }
}
