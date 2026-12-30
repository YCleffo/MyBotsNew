import {writeFile} from 'node:fs/promises'
import openapiTS,{astToString} from 'openapi-typescript'
import ts from 'typescript'

const nodes=await openapiTS(new URL('./openapi.json',import.meta.url),{
  transform(schema) {
    if(schema.type==='string' && (schema.format==='binary'||schema.contentMediaType==='application/octet-stream'))return ts.factory.createTypeReferenceNode('Blob')
  },
})
await writeFile(new URL('./src/schema.ts',import.meta.url),'// Generated from the shared MyBots API. Run npm run contract to refresh.\n'+astToString(nodes))
