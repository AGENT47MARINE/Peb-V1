import { api } from '../../src/api/client';
import { CredentialsForm } from '../../src/components/CredentialsForm';

export default function Signup() {
  return (
    <CredentialsForm
      title="Create an account"
      action="Sign up"
      submit={(body) => api.POST('/auth/signup', { body })}
    />
  );
}
